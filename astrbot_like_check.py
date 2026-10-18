#!/usr/bin/env python3
"""照抄 AstrBot 插件的解析判据，用来离线验证 xnitter 的输出。

这里的正则/分支不是「本项目的实现」，而是从 AstrBot 插件
astrbot_plugin_nitter_tweets 的 media_support/ 里逐条摘出来的等价物：
client.py 的 _parse_rss、html_backend/parser.py 的 parse_timeline_html、
html_backend/modes.py 的 classify_page。
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

MEDIA_SRC_RE = re.compile(r"(?i)/pic/(?:media|[a-z0-9_]+_video_thumb)(?:/|%2f)")
STATUS_LINK_RE = re.compile(r"href=\"/(?P<user>[A-Za-z0-9_]+)/status(?:es)?/(?P<id>\d+)\"")
CONTENT_RE = re.compile(r'<div class="tweet-content[^"]*"[^>]*>(.*?)</div>', re.S)
CONTENT_ALT_RE = re.compile(
    r'<div class="tweet-body[^"]*"[^>]*>.*?<div class="tweet-content[^"]*"[^>]*>(.*?)</div>',
    re.S)
DATE_RE = re.compile(r'<span class="tweet-date">\s*<a[^>]*title="([^"]+)"')
NEXT_CURSOR_RE = re.compile(r'class="show-more".*?href="[^"]*cursor=([A-Za-z0-9_\-%=]+)', re.S)
CURSOR_ANY_RE = re.compile(r"cursor=([A-Za-z0-9_\-%=]+)")
ERROR_PANEL_RE = re.compile(r'class="error-panel"')
ERROR_TITLE_RE = re.compile(r"login|log in|sign in|maintenance|error|not found|unavailable|access denied", re.I)
OK_MARKERS = ('class="timeline"', 'class="timeline-item"', 'class="tweet-content"',
              'class="show-more"')
TITLE_RE = re.compile(r"<title>(.*?)</title>", re.S)


def rss_check(text: str):
    """等价于插件 client.py 的 _parse_rss + _has_author_media + 水位计算。"""
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        return False, "命中 _UNSAFE_XML_DECLARATION_RE"
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return False, f"XML 解析失败: {exc}"
    if root.tag != "rss":
        return False, f"根节点不是 rss 而是 {root.tag}"
    channel = root.find("channel")
    if channel is None:
        return False, "没有 channel"
    items = channel.findall("item")
    if not items:
        return False, "没有任何 item"
    ids: list[str] = []
    for idx, item in enumerate(items):
        title = (item.findtext("title") or "").strip()
        desc = item.findtext("description") or ""
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        if not title:
            return False, f"第 {idx} 条没有 title"
        if not link:
            return False, f"第 {idx} 条没有 link"
        m = re.search(r"/status/(\d+)", link)
        if not m:
            return False, f"第 {idx} 条 link 里没有数字 status id: {link}"
        ids.append(m.group(1))
        if pub:
            try:
                if parsedate_to_datetime(pub) is None:
                    return False, f"第 {idx} 条 pubDate 无法解析: {pub}"
            except Exception as exc:
                return False, f"第 {idx} 条 pubDate 解析异常: {exc}"
        else:
            return False, f"第 {idx} 条没有 pubDate"
        if "<description>" not in ET.tostring(item, encoding="unicode"):
            return False, f"第 {idx} 条没有 description"
        del desc
    # 水位 = 第一条 item 的 id（插件假设 newest-first）
    if int(ids[0]) < int(ids[-1]):
        return False, f"顺序疑似旧→新（首 {ids[0]} 末 {ids[-1]}）"
    return True, f"{len(items)} 条, 首 id {ids[0]}, 水位可用"


def html_check(text: str):
    """等价于插件 parser.py 的 parse_timeline_html + modes.classify_page。"""
    if "timeline-item" not in text:
        return False, "页面不含 timeline-item（插件直接返回空）"
    if ERROR_PANEL_RE.search(text):
        return False, "命中 error-panel"
    title_m = TITLE_RE.search(text)
    title = title_m.group(1) if title_m else ""
    if ERROR_TITLE_RE.search(title):
        return False, f"标题命中错误关键词: {title!r}"
    if not any(marker in text for marker in OK_MARKERS):
        return False, "没有任何 ok 标记"
    chunks = re.split(r'(?=<div class="timeline-item\b)', text)
    chunks = [c for c in chunks if 'class="timeline-item"' in c]
    if not chunks:
        return False, "切不出 timeline-item 块"
    parsed = 0
    with_date = 0
    with_media = 0
    for chunk in chunks:
        if "tweet-content" not in chunk and "tweet-body" not in chunk:
            continue
        m = STATUS_LINK_RE.search(chunk)
        if not m:
            continue
        parsed += 1
        content = CONTENT_RE.search(chunk) or CONTENT_ALT_RE.search(chunk)
        if content is None:
            return False, "有 status 链接但取不到 tweet-content"
        if DATE_RE.search(chunk):
            with_date += 1
        body = content.group(1)
        if re.search(r'class="still-image"', chunk) or "/pic/" in chunk:
            with_media += 1
    if parsed == 0:
        return False, "没有任何可解析的推文"
    next_cursor = NEXT_CURSOR_RE.search(text) or CURSOR_ANY_RE.search(text)
    return True, (f"{parsed} 条可解析 / {with_date} 条有日期 / {with_media} 条有媒体"
                  f" / 游标 {'有' if next_cursor else '无'}")
