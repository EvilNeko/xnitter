#!/usr/bin/env python3
"""把 Page 渲染成 Nitter 兼容的 HTML。

插件（media_support/html_backend/parser.py）的判据是硬编码的，所以这里的 DOM
必须严格对齐：class="timeline-item" / "tweet-content" / "tweet-date" /
"attachments" / "still-image" / "show-more"，状态链接形如 /<user>/status/<数字>。
"""
from __future__ import annotations

import html
import urllib.parse

from xn_config import Config
from xn_parse import Page, Tweet

# Nitter 的日期写法，插件会解析 title="..."
DATE_FMT = "%b %d, %Y · %H:%M UTC"

PAGE_CSS = """
:root { color-scheme: light dark; }
* { box-sizing: border-box; }
body { margin: 0 auto; max-width: 680px; padding: 0 12px 48px;
       font: 15px/1.45 -apple-system, "Segoe UI", Roboto, "Helvetica Neue", sans-serif; }
a { color: inherit; text-decoration: none; }
a:hover { text-decoration: underline; }
.page-title { font-size: 20px; font-weight: 700; padding: 14px 0 6px; }
.profile-card { display: flex; gap: 12px; padding: 12px 0; border-bottom: 1px solid #8883; }
.profile-card img { width: 64px; height: 64px; border-radius: 50%; }
.profile-bio { white-space: pre-wrap; margin: 6px 0; }
.profile-stats span { margin-right: 12px; color: #888; }
.timeline { list-style: none; margin: 0; padding: 0; }
.timeline-item { display: flex; gap: 10px; padding: 12px 0; border-bottom: 1px solid #8883; }
.timeline-item .tweet-avatar img { width: 44px; height: 44px; border-radius: 50%; }
.tweet-body { flex: 1; min-width: 0; }
.tweet-header { display: flex; flex-wrap: wrap; gap: 5px; align-items: baseline; }
.fullname { font-weight: 700; }
.username, .tweet-date { color: #888; }
.retweet-header { color: #888; font-size: 13px; margin-bottom: 4px; }
.tweet-content { white-space: pre-wrap; overflow-wrap: anywhere; margin: 4px 0; }
.tweet-content a { color: #1d9bf0; }
.attachments { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.attachments img, .attachments video { max-width: 100%; max-height: 380px; border-radius: 10px; }
.attachments .still-image { display: inline-block; }
.quote { border: 1px solid #8884; border-radius: 10px; padding: 8px; margin-top: 8px; }
.quote .tweet-content { font-size: 14px; }
.tweet-stats { color: #888; font-size: 13px; margin-top: 6px; }
.show-more { display: block; text-align: center; padding: 18px; color: #1d9bf0; }
.error-panel { padding: 24px 0; }
footer { color: #888; font-size: 13px; padding-top: 24px; }
"""


def _esc(text: str) -> str:
    return html.escape(text or "", quote=True)


def _url(base: str, path: str) -> str:
    return base + path


def _media_block(tweet: Tweet, base: str) -> str:
    if not tweet.media:
        return ""
    out = []
    for media in tweet.media:
        local = f"/pic/{media.pic_path}"
        if media.kind == "photo":
            out.append(
                f'<a class="still-image" href="{_esc(local)}">'
                f'<img src="{_esc(local)}" alt="{_esc(media.alt)}" loading="lazy"></a>')
        else:
            poster = _esc(local) if media.thumb else ""
            src = _esc(media.video_url or tweet.permalink())
            inner = (f'<img src="{poster}" alt="{_esc(media.alt)}" loading="lazy">'
                     if poster else "[video]")
            out.append(f'<a class="video-link" href="{src}">{inner}</a>')
    return '<div class="attachments">' + "".join(out) + "</div>"


def render_tweet(tweet: Tweet, base: str) -> str:
    author = tweet.author
    screen = author.screen_name or "i"
    sid = tweet.status_id
    status_path = f"/{urllib.parse.quote(tweet.url_user or screen)}/status/{sid}"

    header = ""
    if tweet.is_retweet and tweet.retweeter is not None:
        header = (f'<div class="retweet-header">'
                  f'<span class="icon-retweet"></span> '
                  f'{_esc(tweet.retweeter.name or tweet.retweeter.screen_name)} '
                  f"retweeted</div>")

    date_title = tweet.created_at.strftime(DATE_FMT) if tweet.created_at else ""
    quoted = ""
    if tweet.quoted is not None and (tweet.quoted_text or tweet.quoted_url):
        quoted = (
            '<div class="quote">'
            f'<a href="/{_esc(tweet.quoted.screen_name)}">'
            f'<span class="fullname">{_esc(tweet.quoted.name)}</span> '
            f'<span class="username">@{_esc(tweet.quoted.screen_name)}</span></a>'
            f'<div class="tweet-content">{_esc(tweet.quoted_text)}</div>'
            "</div>")

    avatar = (f'<img src="{_esc(author.avatar)}" alt="" loading="lazy">'
              if author.avatar else "")
    return (
        '<div class="timeline-item">'
        f'<div class="tweet-avatar"><a href="/{_esc(screen)}">{avatar}</a></div>'
        '<div class="tweet-body">'
        + header +
        '<div class="tweet-header">'
        f'<a class="tweet-link" href="{_esc(status_path)}">'
        f'<span class="fullname">{_esc(author.name or screen)}</span></a>'
        f'<a class="username" href="/{_esc(screen)}">@{_esc(screen)}</a>'
        '<span class="tweet-date">'
        f'<a href="{_esc(status_path)}" title="{_esc(date_title)}">{_esc(date_title)}</a>'
        "</span>"
        "</div>"
        f'<div class="tweet-content">{_esc(tweet.text)}</div>'
        + _media_block(tweet, base)
        + quoted +
        '<div class="tweet-stats">'
        f'<span class="tweet-stat"><span class="icon-comment"></span>{tweet.reply_count}</span>'
        f'<span class="tweet-stat"><span class="icon-retweet"></span>{tweet.retweet_count}</span>'
        f'<span class="tweet-stat"><span class="icon-heart"></span>{tweet.like_count}</span>'
        f'<span class="tweet-stat"><span class="icon-views"></span>{tweet.view_count}</span>'
        "</div>"
        "</div></div>"
    )


def _shell(cfg: Config, title: str, body: str) -> bytes:
    doc = (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="referrer" content="no-referrer">'
        f"<title>{_esc(title)}</title>"
        f'<link rel="stylesheet" href="/css/style.css?v={_esc(cfg.version)}">'
        "</head><body>"
        f"{body}"
        f'<footer>{_esc(cfg.instance_name)} · data from X GraphQL</footer>'
        "</body></html>\n"
    )
    return doc.encode("utf-8")


def render_timeline(page: Page, cfg: Config, title: str, path: str,
                    *, show_profile: bool = True) -> bytes:
    base = cfg.base_url
    profile = ""
    if show_profile and page.profile is not None:
        p = page.profile
        avatar = (f'<img src="{_esc(p.avatar)}" alt="" loading="lazy">'
                  if p.avatar else "")
        banner = (f'<div class="profile-banner">'
                  f'<img src="{_esc(p.banner)}" alt=""></div>' if p.banner else "")
        profile = (
            '<div class="profile-card">'
            f'<a class="profile-avatar" href="/{_esc(p.screen_name)}">{avatar}</a>'
            '<div class="profile-info">'
            f'<div class="profile-titles"><span class="fullname">{_esc(p.name)}</span> '
            f'<span class="username">@{_esc(p.screen_name)}</span></div>'
            f'<div class="profile-bio">{_esc(p.description)}</div>'
            f'<div class="profile-stats"><span>{p.tweets} tweets</span>'
            f"<span>{p.following} following</span>"
            f"<span>{p.followers} followers</span></div>"
            "</div></div>" + banner)

    items = "".join(render_tweet(t, base) for t in page.tweets)
    if not items:
        items = ('<div class="timeline-item"><div class="tweet-body">'
                 '<div class="tweet-content">No tweets available.</div>'
                 "</div></div>")

    more = ""
    if page.bottom_cursor:
        cursor = urllib.parse.quote(page.bottom_cursor, safe="")
        more = (f'<div class="show-more"><a href="{_esc(path)}?cursor={cursor}">'
                "Load more</a></div>")

    body = (f'<div class="page-title">{_esc(title)}</div>'
            + profile +
            '<div class="timeline">' + items + "</div>" + more)
    return _shell(cfg, title, body)


def render_error(cfg: Config, title: str, message: str, status: int = 502) -> bytes:
    body = (f'<div class="error-panel"><h1 class="page-title">{_esc(title)}</h1>'
            f"<p>{_esc(message)}</p></div>")
    return _shell(cfg, title, body)
