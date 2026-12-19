#!/usr/bin/env python3
"""把 X GraphQL 的响应解析成统一的 Tweet/User 结构。

X 现在的返回结构混用了新旧两套命名（snake_case 的 legacy 与 camelCase 的新字段），
因此这里所有字段都用「取第一个存在者」的方式读取。
"""
from __future__ import annotations

import base64
import html
import json
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

_WS_RE = re.compile(r"[ \t]+")
_NL_RE = re.compile(r"\n{3,}")
_EMPTY_MS = 1288834974657


# ---------------------------------------------------------------- 工具

def first(*values: Any) -> Any:
    for v in values:
        if v in (None, "", [], {}):
            continue
        # Python 里 None 被 str() 之后会变成字面量 "None"，X 的某些字段就这样，
        # 必须当成缺失，否则会渲染出 "None" 这种脏数据。
        if isinstance(v, str) and v.strip() in ("", "None"):
            continue
        return v
    return None


def as_list(value: Any) -> list:
    """first() 现在可能明确返回 None，所以取列表一律走这里。"""
    if isinstance(value, list):
        return value
    return []


def as_dict(value: Any, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value
    return {} if default is None else default


def dig(obj: Any, *path: str) -> Any:
    cur = obj
    for key in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def snowflake_ms(status_id: str) -> int | None:
    try:
        return (int(status_id) >> 22) + _EMPTY_MS
    except (TypeError, ValueError):
        return None


def parse_created_at(raw: Any) -> datetime | None:
    """兼容 Twitter 的 'Tue Apr 07 20:04:19 +0000 2020' 与 ISO 两种写法。"""
    if not raw:
        return None
    text = str(raw).strip()
    for fmt in ("%a %b %d %H:%M:%S %z %Y", "%Y-%m-%dT%H:%M:%S.%fZ",
                "%Y-%m-%dT%H:%M:%SZ"):
        try:
            dt = datetime.strptime(text, fmt)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def decode_entry_id(entry_id: str) -> str:
    try:
        return base64.b64decode(entry_id + "==").decode("utf-8", "replace")
    except Exception:
        return ""


# ---------------------------------------------------------------- 数据结构

@dataclass
class Media:
    kind: str            # photo / video / gif
    url: str             # 原图地址（pbs.twimg.com/media/...）
    thumb: str = ""
    video_url: str = ""
    alt: str = ""

    @property
    def basename(self) -> str:
        path = self.url.split("?")[0]
        return path.rsplit("/", 1)[-1]

    @property
    def rel_path(self) -> str:
        """pbs.twimg.com 之后的完整路径，保留目录。

        照片是 media/<file>，GIF 是 tweet_video_thumb/<file>，
        amplify 视频封面是 amplify_video_thumb/<video_id>/img/<file>——
        只取 basename 会让后两者在媒体代理里 404。
        """
        raw = self.url.split("?")[0]
        marker = "pbs.twimg.com/"
        if marker in raw:
            return raw.split(marker, 1)[1]
        return self.basename

    @property
    def pic_path(self) -> str:
        """本实例 /pic/ 之后的部分：统一用 media/ 前缀包一层，保证含 /pic/media/。

        插件只把 /pic/media/... 当作者媒体去下载，所以不能直接输出
        /pic/tweet_video_thumb/...。
        """
        rel = self.rel_path.lstrip("/")
        if not rel.startswith("media/"):
            rel = "media/" + rel
        return urllib.parse.quote(rel, safe="/")

    @property
    def ext(self) -> str:
        name = self.basename
        if "." in name:
            return name.rsplit(".", 1)[-1].lower()
        return "jpg"


@dataclass
class Author:
    rest_id: str = ""
    screen_name: str = ""
    name: str = ""
    avatar: str = ""
    verified: bool = False
    description: str = ""
    followers: int = 0
    following: int = 0
    banner: str = ""
    location: str = ""
    created_at: str = ""
    tweets: int = 0

    @property
    def handle(self) -> str:
        return "@" + self.screen_name if self.screen_name else ""

    def profile_url(self) -> str:
        return f"https://x.com/{self.screen_name}"


@dataclass
class Tweet:
    status_id: str = ""
    author: Author = field(default_factory=Author)
    text: str = ""
    created_at: datetime | None = None
    media: list[Media] = field(default_factory=list)
    reply_count: int = 0
    retweet_count: int = 0
    like_count: int = 0
    quote_count: int = 0
    view_count: int = 0
    lang: str = ""
    is_retweet: bool = False
    retweeter: Author | None = None
    is_pinned: bool = False
    quoted: Author | None = None
    quoted_text: str = ""
    quoted_url: str = ""
    reply_to: str = ""
    permalink_user: str = ""

    @property
    def url_user(self) -> str:
        return self.permalink_user or self.author.screen_name

    def permalink(self) -> str:
        return f"https://x.com/{self.url_user}/status/{self.status_id}"

    def local_permalink(self, base: str) -> str:
        return f"{base}/{self.url_user}/status/{self.status_id}"

    def is_video(self) -> bool:
        return any(m.kind in ("video", "gif") for m in self.media)

    def sort_key(self) -> int:
        if self.created_at is not None:
            return int(self.created_at.timestamp())
        ms = snowflake_ms(self.status_id)
        return int(ms / 1000) if ms else 0


@dataclass
class Page:
    tweets: list[Tweet] = field(default_factory=list)
    top_cursor: str = ""
    bottom_cursor: str = ""
    profile: Author | None = None


# ---------------------------------------------------------------- 解析

def _author_from(result: dict) -> Author:
    core = as_dict(result.get("core"))
    legacy = as_dict(result.get("legacy"))
    counts = as_dict(result.get("relationship_counts"))
    return Author(
        rest_id=str(first(result.get("rest_id"), core.get("rest_id"), "") or ""),
        screen_name=str(first(core.get("screen_name"), legacy.get("screen_name"), "") or ""),
        name=str(first(core.get("name"), legacy.get("name"), "") or ""),
        avatar=str(first(dig(result, "avatar", "image_url"),
                         legacy.get("profile_image_url_https"), "") or ""),
        banner=str(first(dig(result, "banner", "image_url"), "") or ""),
        verified=bool(first(result.get("is_blue_verified"),
                            legacy.get("verified"), False)),
        description=str(first(dig(result, "profile_bio", "description"),
                              legacy.get("description"), "") or ""),
        followers=int(first(counts.get("followers"), legacy.get("followers_count"), 0) or 0),
        following=int(first(counts.get("following"), legacy.get("friends_count"), 0) or 0),
        location=str(first(result.get("location"), "") or ""),
        created_at=str(first(dig(result, "core", "created_at"),
                             legacy.get("created_at"), "") or ""),
        tweets=int(first(counts.get("tweets"), 0) or 0),
    )


def _media_from(tweet: dict) -> list[Media]:
    raw = first(tweet.get("media_entities"),
                dig(tweet, "legacy", "extended_entities", "media"),
                dig(tweet, "legacy", "entities", "media"))
    out: list[Media] = []
    for m in as_list(raw):
        if not isinstance(m, dict):
            continue
        kind = str(first(m.get("type"), "photo"))
        url = str(first(m.get("media_url_https"), m.get("url"), ""))
        variants = dig(m, "video_info", "variants")
        best = ""
        best_rate = -1
        for v in as_list(variants):
            if not isinstance(v, dict):
                continue
            bitrate = int(v.get("bitrate") or 0)
            if bitrate > best_rate and str(v.get("content_type", "")).startswith("video"):
                best_rate, best = bitrate, str(v.get("url", ""))
        thumb = str(first(m.get("media_url_https"), m.get("url"), ""))
        if kind == "photo":
            url = url.split("?")[0]
        out.append(Media(kind=kind, url=url, thumb=thumb,
                         video_url=best, alt=str(m.get("ext_alt_text") or "")))
    return out


def _text_of(tweet: dict) -> str:
    note = dig(tweet, "note_tweet", "note_tweet_results", "result", "text")
    if note:
        return str(note)
    for cand in (dig(tweet, "details", "full_text"),
                 dig(tweet, "legacy", "full_text"),
                 tweet.get("full_text")):
        if cand:
            return str(cand)
    return ""


def _tweet_from(result: dict) -> Tweet | None:
    if not isinstance(result, dict):
        return None
    typename = result.get("__typename")
    if typename and typename not in ("Tweet", "TweetWithVisibilityResults"):
        return None
    if typename == "TweetWithVisibilityResults":
        result = as_dict(result.get("tweet"), result)
    sid = str(first(result.get("rest_id"), result.get("id_str"), ""))
    if not sid.isdigit():
        return None

    author_res = as_dict(dig(result, "core", "user_results", "result"))
    author = _author_from(author_res) if author_res else Author()

    tweet = Tweet(
        status_id=sid,
        author=author,
        text=html.unescape(_text_of(result)),
        created_at=parse_created_at(first(dig(result, "legacy", "created_at"),
                                          dig(result, "details", "created_at"),
                                          result.get("created_at"))),
        media=_media_from(result),
        lang=str(first(dig(result, "legacy", "lang"), result.get("lang"), "")),
        reply_to=str(first(dig(result, "legacy", "in_reply_to_status_id_str"),
                           dig(result, "reply_to_results", "rest_id"), "")),
    )
    counts = as_dict(result.get("counts"))
    legacy = as_dict(result.get("legacy"))
    tweet.reply_count = int(first(counts.get("reply_count"), legacy.get("reply_count"), 0) or 0)
    tweet.retweet_count = int(first(counts.get("retweet_count"), legacy.get("retweet_count"), 0) or 0)
    tweet.like_count = int(first(counts.get("favorite_count"), legacy.get("favorite_count"), 0) or 0)
    tweet.quote_count = int(first(counts.get("quote_count"), legacy.get("quote_count"), 0) or 0)
    views = as_dict(result.get("views"))
    tweet.view_count = int(first(views.get("count"), 0) or 0)

    # 转推：permalink 必须指向原作者，否则插件的「只看原创」会把转推当成原创
    rt = as_dict(result.get("retweeted_status_result"))
    if rt:
        orig = _tweet_from(as_dict(rt.get("result")))
        if orig is not None:
            tweet.is_retweet = True
            tweet.retweeter = author
            tweet.author = orig.author
            tweet.permalink_user = orig.author.screen_name
    if not tweet.permalink_user:
        tweet.permalink_user = tweet.author.screen_name or "i"

    # 引用推文
    qt = as_dict(result.get("quoted_status_result") or result.get("quoted_tweet_results"))
    qres = qt.get("result")
    if isinstance(qres, dict):
        qauthor_res = as_dict(dig(qres, "core", "user_results", "result"))
        if qauthor_res:
            tweet.quoted = _author_from(qauthor_res)
        tweet.quoted_text = html.unescape(_text_of(qres))
        qsid = str(first(qres.get("rest_id"), ""))
        if tweet.quoted and qsid:
            tweet.quoted_url = f"https://x.com/{tweet.quoted.screen_name}/status/{qsid}"
    return tweet


def _iter_instructions(instructions: Any) -> Iterable[dict]:
    if isinstance(instructions, list):
        yield from (b for b in instructions if isinstance(b, dict))
    elif isinstance(instructions, dict):
        yield from (b for b in instructions.values() if isinstance(b, dict))


def _walk_entry(entry: dict):
    """产出 (tweet_result, is_pinned, social_context)。"""
    content = as_dict(entry.get("content"))

    # TimelineTimelineModule：UserMedia 把多条推文装在
    # content.items[].item.itemContent 里（2026-12 起实测的媒体时间线结构）。
    wrapped_items = content.get("items")
    if isinstance(wrapped_items, list):
        for wrapped in wrapped_items:
            item = as_dict(as_dict(wrapped).get("item")).get("itemContent")
            if isinstance(item, dict) and item.get("itemType") == "TimelineTweet":
                yield as_dict(item.get("tweet_results")).get("result"), False, \
                    as_dict(as_dict(item.get("socialContext")).get("text")) or ""
        return

    item = content.get("itemContent") or content.get("content")
    if isinstance(item, dict) and item.get("itemType") == "TimelineTweet":
        yield as_dict(item.get("tweet_results")).get("result"), False, \
            as_dict(as_dict(item.get("socialContext")).get("text")) or ""
        return
    if isinstance(item, dict):
        inner = as_dict(item.get("content"))
        if inner.get("itemType") == "TimelineTweet":
            yield as_dict(inner.get("tweet_results")).get("result"), True, "Pinned"


def parse_page(payload: dict, *, with_profile: bool = False) -> Page:
    """从 UserTweets / SearchTimeline / UserByScreenName 的响应里取推文与游标。"""
    page = Page()
    data = as_dict(payload.get("data"))

    container = data.get("user") or data.get("user_result")
    result = as_dict(container).get("result") if container else None
    if isinstance(result, dict) and with_profile:
        page.profile = _author_from(result)

    if isinstance(result, dict):
        tl = result.get("timeline_response") or result.get("timeline") or {}
    else:
        tl = {}

    search = data.get("search_by_raw_query")
    if isinstance(search, dict):
        tl = search.get("search_timeline") or search.get("timeline") or {}

    if isinstance(tl, dict) and "timeline" in tl and isinstance(tl["timeline"], dict):
        tl = tl["timeline"]

    instructions = tl.get("instructions") if isinstance(tl, dict) else None

    seen: set[str] = set()
    items: list[tuple[int, Tweet]] = []
    order = 0
    for block in _iter_instructions(instructions):
        entries = []
        if isinstance(block.get("entries"), list):
            entries = block["entries"]
        elif isinstance(block.get("entry"), dict):
            entries = [block["entry"]]
        for entry in entries:
            content = as_dict(entry.get("content"))
            ctype = str(content.get("entryType") or content.get("__typename") or "")
            if "Cursor" in ctype:
                cursor_type = str(first(content.get("cursorType"),
                                        dig(content, "cursorType"), "")).lower()
                value = str(content.get("value") or "")
                if not value:
                    continue
                if "top" in cursor_type:
                    page.top_cursor = value
                else:
                    page.bottom_cursor = value
                continue
            for raw, pinned, _ctx in _walk_entry(entry):
                tweet = _tweet_from(raw or {})
                if tweet is None or tweet.status_id in seen:
                    continue
                seen.add(tweet.status_id)
                tweet.is_pinned = pinned
                items.append((order, tweet))
                order += 1

    page.tweets = [t for _, t in sorted(items, key=lambda p: p[0])]
    return page


def parse_user_page(payload: dict, username: str) -> Page:
    """UserByScreenName 的响应 -> Page(profile=...)。"""
    page = Page()
    result = dig(payload, "data", "user", "result")
    if not isinstance(result, dict):
        result = dig(payload, "data", "user_result", "result")
    if isinstance(result, dict):
        author = _author_from(result)
        if not author.screen_name:
            author.screen_name = username
        page.profile = author
    return page


def json_load(data: bytes) -> dict:
    try:
        return json.loads(data.decode("utf-8", "replace"))
    except Exception:
        return {}
