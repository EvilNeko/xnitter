#!/usr/bin/env python3
"""xnitter 的 HTTP 层：Nitter 兼容路由。

对外提供插件需要的全部路径：
  GET /<user>                     时间线 HTML
  GET /<user>/rss                 时间线 RSS
  GET /<user>/media/rss           仅媒体 RSS
  GET /<user1,user2>/rss          合并 RSS
  GET /<user>/status/<id>         单条 HTML（含 __NITTER_STATUS__ 数据块）
  GET /search?f=tweets&q=...      搜索 HTML
  GET /hashtag/<tag>              标签 HTML
  GET /pic/media/<file>           图片代理
  GET /css/style.css              样式
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import xn_html
import xn_rss
from xn_api import XClient, XError
from xn_config import Config
from xn_parse import Page, Tweet

log = logging.getLogger("xnitter.http")

USER_RE = re.compile(r"^[A-Za-z0-9_]{1,20}$")
LIST_ID_RE = re.compile(r"^\d{1,25}$")
MEDIA_FILE_RE = re.compile(r"^[A-Za-z0-9_-]{5,40}(?:\.(?:jpg|jpeg|png|webp|gif))?$")
ALLOWED_SIZES = ("orig", "4096x4096", "large", "medium", "small")
CACHE_MAX_AGE = 60


class BadRequest(Exception):
    def __init__(self, message: str, status: int = 404):
        super().__init__(message)
        self.status = status


class App:
    """路由 + 取数 + 渲染，与 HTTP 细节解耦，便于自测。"""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.client = XClient(cfg)
        self.media_lock = threading.Semaphore(2)
        self.opener = urllib.request.build_opener()

    # ------------------------------------------------------------ 路由

    def handle(self, path: str, query: dict[str, list[str]]):
        """返回 (status, content_type, body_bytes)。"""
        cfg = self.cfg
        raw_segments = [s for s in path.split("/") if s != ""]
        segments = [urllib.parse.unquote(s) for s in raw_segments]

        if not segments:
            return self._home()
        head = segments[0]

        # 静态资源
        if head == "css" and len(segments) == 2 and segments[1] == "style.css":
            return 200, "text/css; charset=utf-8", xn_html.PAGE_CSS.encode("utf-8")
        if head == "pic" and len(segments) >= 3 and segments[1] == "media":
            return self._media("/".join(segments[2:]), query)

        # 搜索 / 标签
        if head == "search":
            return self._search(query)
        if head == "hashtag" and len(segments) == 2:
            return self._hashtag(segments[1])

        # 列表：本实例不实现，但保留路由形态（插件对列表有独立入口）
        if head == "i" and len(segments) >= 3 and segments[1] == "lists":
            list_id = segments[2]
            if not LIST_ID_RE.match(list_id):
                raise BadRequest("Invalid list id", 404)
            wants_rss = len(segments) >= 4 and segments[-1] == "rss"
            return self._page_response(Page(), f"List {list_id}",
                                       f"/i/lists/{list_id}", wants_rss)

        # /<user>/status/<id>
        if len(segments) >= 3 and segments[1] == "status":
            return self._status(segments[0], segments[2])

        # /<user>/rss 与 /<user>/media/rss 与 /<user1,user2>/rss
        if segments[-1] == "rss":
            media_only = len(segments) >= 3 and segments[-2] == "media"
            who = segments[0]
            return self._rss(who, media_only)

        # /<user>
        if len(segments) == 1:
            return self._user_page(segments[0], query)

        raise BadRequest(f"Not found: /{'/'.join(segments)}", 404)

    # ------------------------------------------------------------ 各路由实现

    def _home(self):
        title = f"{self.cfg.instance_name}"
        body = (f'<div class="page-title">{xn_html._esc(title)}</div>'
                '<div class="timeline"><div class="timeline-item">'
                '<div class="tweet-body"><div class="tweet-content">'
                "A minimal Nitter-compatible instance backed by the X GraphQL API. "
                "Try /&lt;username&gt; or /&lt;username&gt;/rss."
                "</div></div></div></div>")
        return 200, "text/html; charset=utf-8", xn_html._shell(self.cfg, title, body)

    def _user_page(self, user: str, query: dict[str, list[str]]):
        if not USER_RE.match(user):
            raise BadRequest(f"Invalid user: {user}", 404)
        cursor = _first(query, "cursor")
        page = self.client.user_timeline(user, cursor)
        return self._page_response(page, f"{user}", f"/{user}", False)

    def _rss(self, who: str, media_only: bool):
        users = [u for u in who.split(",") if u]
        if not users or any(not USER_RE.match(u) for u in users):
            raise BadRequest(f"Invalid user list: {who}", 404)
        tweets: list[Tweet] = []
        profile = None
        if len(users) == 1:
            page = (self.client.user_media(users[0]) if media_only
                    else self.client.user_timeline(users[0]))
            tweets = page.tweets
            profile = page.profile
        else:
            for user in users:
                try:
                    got = self.client.user_timeline(user)
                except XError as exc:
                    log.warning("合并 RSS: %s 抓取失败 %s", user, exc)
                    continue
                tweets.extend(got.tweets)
            tweets = _merge_unique(tweets)
        if media_only:
            tweets = [t for t in tweets if t.media]
        tweets = _newest_first(tweets)[: self.cfg.rss_max_items]
        title = who if len(users) > 1 else users[0]
        if media_only:
            title = f"{title} media"
        name = profile.name if profile else title
        link = f"{self.cfg.base_url}/{who}{'/media' if media_only else ''}/rss"
        body = xn_rss.render_rss(tweets, self.cfg, f"{name} / {self.cfg.instance_name}",
                                 link, f"Tweets from {who}")
        return 200, "application/rss+xml; charset=utf-8", body

    def _status(self, user: str, status_id: str):
        if not status_id.isdigit():
            raise BadRequest(f"Invalid status id: {status_id}", 404)
        tweet = self.client.tweet_by_id(status_id)
        if tweet is None:
            raise BadRequest(f"Status {status_id} not found", 404)
        if not tweet.author.screen_name:
            tweet.author.screen_name = user
        if not tweet.permalink_user:
            tweet.permalink_user = tweet.author.screen_name or user
        page = Page(tweets=[tweet], profile=tweet.author)
        return self._page_response(page, f"{tweet.author.screen_name or user}",
                                   f"/{user}/status/{status_id}", False,
                                   cursor_disabled=True)

    def _search(self, query: dict[str, list[str]]):
        q = _first(query, "q")
        if not q:
            raise BadRequest("Missing q", 400)
        cursor = _first(query, "cursor")
        product = "Top" if _first(query, "f") == "top" else "Latest"
        page = self.client.search(q, cursor, product)
        path = f"/search?f={'top' if product == 'Top' else 'tweets'}" \
               f"&q={urllib.parse.quote(q)}"
        return self._page_response(page, f'Search: {q}', path, False)

    def _hashtag(self, tag: str):
        query = self.client.search(f"#{tag}", "", "Latest")
        return self._page_response(query, f"#{tag}", f"/hashtag/{tag}", False)

    # ------------------------------------------------------------ 渲染封装

    def _page_response(self, page: Page, title: str, path: str,
                       as_rss: bool, cursor_disabled: bool = False):
        if as_rss:
            body = xn_rss.render_rss(_newest_first(page.tweets)[: self.cfg.rss_max_items],
                                     self.cfg, f"{title} / {self.cfg.instance_name}",
                                     self.cfg.base_url + path, f"Tweets for {title}")
            return 200, "application/rss+xml; charset=utf-8", body
        if cursor_disabled:
            page.bottom_cursor = ""
        body = xn_html.render_timeline(page, self.cfg, title, path, show_profile=True)
        return 200, "text/html; charset=utf-8", body

    # ------------------------------------------------------------ 媒体代理

    def _media(self, rest: str, query: dict | None = None):
        rest = urllib.parse.unquote(rest.split("?")[0]).strip("/")
        name = rest.rsplit("/", 1)[-1]
        size = "orig"
        # 尺寸也可能来自真正的查询串（/<file>?name=small）
        if query:
            size = str(_first(query, "name") or size).lower()
        if not MEDIA_FILE_RE.match(name):
            raise BadRequest(f"Invalid media name: {name}", 404)
        if size not in ALLOWED_SIZES:
            size = "orig"
        # 图片原始 URL 自带 ?name=<原尺寸>，必须先剥掉查询串再拼，否则
        # ?name=orig?name=small 会让服务端忽略 size，永远返回原图。
        bare = name.split("?")[0]
        if "/" in rest:
            # 带子路径（tweet_video_thumb/…、amplify_video_thumb/<id>/img/…）
            # 说明 RSS/HTML 已经把上游路径完整带过来了，照原样取即可。
            tries = [f"https://pbs.twimg.com/{urllib.parse.quote(rest, safe='/')}?name={size}"]
        else:
            # 只有文件名（老格式）：照片在 /media/，视频与 GIF 的封面在
            # /tweet_video_thumb/、/ext_tw_video_thumb/，依次回退尝试。
            stem = bare.rsplit(".", 1)[0] if "." in bare else bare
            variants = [bare]
            if bare.lower().endswith((".jpg", ".jpeg")):
                variants.append(f"{stem}.jpg")
            tries = []
            seen: set[str] = set()
            for prefix in ("media", "tweet_video_thumb", "ext_tw_video_thumb"):
                for variant in variants:
                    url = f"https://pbs.twimg.com/{prefix}/{urllib.parse.quote(variant)}?name={size}"
                    if url not in seen:
                        seen.add(url)
                        tries.append(url)
        last: Exception | None = None
        with self.media_lock:
            for url in tries:
                req = urllib.request.Request(url, headers={
                    "user-agent": self.cfg.user_agent,
                    "referer": "https://x.com/",
                    "accept": "image/avif,image/webp,image/*,*/*;q=0.8",
                })
                try:
                    with self.opener.open(req, timeout=self.cfg.timeout) as resp:
                        data = resp.read(self.cfg.media_max_bytes + 1)
                        ctype = resp.headers.get("Content-Type") or "image/jpeg"
                    if len(data) > self.cfg.media_max_bytes:
                        raise BadRequest("Media too large", 502)
                    return 200, ctype, data
                except urllib.error.HTTPError as exc:
                    last = exc
                    if exc.code in (403, 404):
                        continue
                    raise BadRequest(f"Media upstream {exc.code}", 502)
                except BadRequest:
                    raise
                except Exception as exc:  # 网络问题
                    last = exc
                    continue
        log.warning("媒体代理失败 %s: %s", name, last)
        raise BadRequest("Media unavailable", 502)


# ---------------------------------------------------------------- 纯函数工具

def _first(query: dict[str, list[str]], key: str, default: str = "") -> str:
    values = query.get(key)
    return values[0] if values else default


def _newest_first(tweets: list[Tweet]) -> list[Tweet]:
    """插件用「第一条数字 status id」做去重水位，必须是新→旧。"""
    return sorted(tweets, key=lambda t: t.sort_key(), reverse=True)


def _merge_unique(tweets: list[Tweet]) -> list[Tweet]:
    seen: set[str] = set()
    out: list[Tweet] = []
    for tweet in tweets:
        if tweet.status_id in seen:
            continue
        seen.add(tweet.status_id)
        out.append(tweet)
    return out


# ---------------------------------------------------------------- HTTP 服务器

class Handler(BaseHTTPRequestHandler):
    server_version = "xnitter"
    protocol_version = "HTTP/1.1"

    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    def do_HEAD(self):  # noqa: N802
        self._serve(head_only=True)

    def do_GET(self):  # noqa: N802
        self._serve(head_only=False)

    def _serve(self, head_only: bool) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        started = time.time()
        try:
            status, ctype, body = self.app.handle(parsed.path, query)
        except BadRequest as exc:
            status = exc.status
            ctype = "text/html; charset=utf-8"
            body = xn_html.render_error(self.app.cfg, "Not found", str(exc), status)
        except XError as exc:
            status = exc.status if exc.status in (404, 429) else 502
            ctype = "text/html; charset=utf-8"
            body = xn_html.render_error(self.app.cfg, "Upstream error", str(exc), status)
        except Exception as exc:  # 兜底，别让线程带着异常死掉
            log.exception("未处理异常: %s", exc)
            status = 502
            ctype = "text/html; charset=utf-8"
            body = xn_html.render_error(self.app.cfg, "Internal error", str(exc), status)

        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", f"public, max-age={CACHE_MAX_AGE}")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if not head_only:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            log.info("%s %s -> %s %dB %.0fms", self.command, self.path, status,
                     len(body), (time.time() - started) * 1000)

    def log_message(self, fmt, *args):  # 交给 logging，别直写 stderr
        log.debug("%s - %s", self.address_string(), fmt % args)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, cfg: Config):
        _configure_logging(cfg)
        super().__init__((cfg.host, cfg.port), Handler)
        self.app = App(cfg)
        self.cfg = cfg


def _configure_logging(cfg: Config) -> None:
    """入口是 xnitter.py 的 Server(cfg).serve_forever()，不经过 run()，
    所以日志必须在这里配，否则所有 log.info 都因根 logger 没有 handler 而静默。"""
    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def run(cfg: Config) -> None:
    _configure_logging(cfg)
    Server(cfg).serve_forever()
