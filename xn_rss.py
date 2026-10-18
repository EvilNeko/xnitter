#!/usr/bin/env python3
"""把 Page 渲染成插件能吃的 RSS 2.0。

插件（astrbot_plugin_nitter_tweets）只读 <item> 的 title/description/link/pubDate，
且要求：新→旧排序、desc 里出现 /pic/media/<file> 才算「有作者媒体」、
pubDate 用带时区的 RFC 格式（否则会被当成已归一化不再换算）。
"""
from __future__ import annotations

import html
import re
import urllib.parse
from datetime import datetime, timezone
from email.utils import format_datetime

from xn_config import Config
from xn_parse import Tweet

_TAG_RE = re.compile(r"<[^>]+>")
_MEDIA_MARK = "/pic/media/"


def _esc(text: str) -> str:
    return html.escape(text or "", quote=True)


def media_local_url(base: str, tweet: Tweet, index: int) -> str:
    """把图片换成本实例的 /pic/media/<rel_path>，让插件判据与 Nitter 完全一致。

    保留上游子路径：GIF 封面在 tweet_video_thumb/、amplify 视频封面在
    amplify_video_thumb/<id>/img/，只留 basename 代理侧就取不到图。
    """
    media = tweet.media[index]
    return f"{base}/pic/{media.pic_path}"


def _text_html(tweet: Tweet) -> str:
    text = _esc(tweet.text).replace("\n", "<br>")
    # 把 @user 和链接变成可点（纯锦上添花，插件不依赖）
    return f"<p>{text}</p>"


def describe(tweet: Tweet, cfg: Config, base: str) -> str:
    parts: list[str] = []
    if tweet.is_retweet and tweet.retweeter is not None:
        who = f"@{tweet.retweeter.screen_name}"
        parts.append(
            f'<p class="retweet-note">RT <a href="{_esc(tweet.retweeter.profile_url())}">'
            f"{_esc(who)}</a></p>")
    parts.append(_text_html(tweet))

    media_html: list[str] = []
    for idx, media in enumerate(tweet.media):
        if media.kind == "photo":
            src = media_local_url(base, tweet, idx)
            media_html.append(
                f'<p><a href="{_esc(src)}" class="still-image">'
                f'<img src="{_esc(src)}" alt="{_esc(media.alt)}"></a></p>')
        else:
            poster = media_local_url(base, tweet, idx) if media.thumb else ""
            link = media.video_url or tweet.permalink()
            img = (f'<img src="{_esc(poster)}" alt="{_esc(media.alt)}">'
                   if poster else "")
            media_html.append(
                f'<p><a href="{_esc(link)}" class="video-link">{img}'
                f"<span>[video]</span></a></p>")
    if media_html:
        parts.append('<div class="attachments">' + "".join(media_html) + "</div>")

    if tweet.quoted is not None and (tweet.quoted_text or tweet.quoted_url):
        quoted_link = _esc(tweet.quoted_url or tweet.quoted.profile_url())
        parts.append(
            f'<blockquote><p><a href="{quoted_link}">'
            f"@{_esc(tweet.quoted.screen_name)}</a>: "
            f"{_esc(tweet.quoted_text)}</p></blockquote>")

    parts.append(
        '<p class="tweet-stats">'
        f'<a href="{_esc(tweet.permalink())}">{_esc(tweet.url_user)}</a>'
        f' · replies {tweet.reply_count} · rts {tweet.retweet_count}'
        f" · likes {tweet.like_count}</p>")
    return "".join(parts)


def _title(tweet: Tweet) -> str:
    name = tweet.author.name or tweet.author.screen_name or "?"
    handle = "@" + (tweet.author.screen_name or "?")
    flat = _TAG_RE.sub(" ", tweet.text or "").strip().replace("\n", " ")
    flat = re.sub(r"\s+", " ", flat)
    if len(flat) > 120:
        flat = flat[:117].rstrip() + "…"
    prefix = f"{name} ({handle})"
    return f"{prefix}: {flat}" if flat else prefix


def _pubdate(tweet: Tweet) -> str:
    if tweet.created_at is None:
        return ""
    try:
        return format_datetime(tweet.created_at)
    except Exception:
        return ""


def render_rss(tweets: list[Tweet], cfg: Config, title: str, link: str,
               description: str = "") -> bytes:
    base = cfg.base_url
    items: list[str] = []
    for tweet in tweets:
        pub = _pubdate(tweet)
        items.append(
            "<item>"
            f"<title>{_esc(_title(tweet))}</title>"
            f"<link>{_esc(tweet.permalink())}</link>"
            f"<guid isPermaLink=\"false\">{_esc(tweet.permalink())}</guid>"
            + (f"<pubDate>{_esc(pub)}</pubDate>" if pub else "")
            + f"<description><![CDATA[{describe(tweet, cfg, base)}]]></description>"
            "</item>"
        )
    body = "".join(items)
    built = format_datetime(datetime.now(timezone.utc))
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">'
        "<channel>"
        f"<title>{_esc(title)}</title>"
        f"<link>{_esc(link)}</link>"
        f"<description>{_esc(description)}</description>"
        f'<atom:link href="{_esc(link)}" rel="self" type="application/rss+xml"/>'
        f"<lastBuildDate>{_esc(built)}</lastBuildDate>"
        f"<generator>{_esc(cfg.instance_name)}</generator>"
        f"{body}"
        "</channel></rss>\n"
    )
    return xml.encode("utf-8")
