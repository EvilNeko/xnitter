#!/usr/bin/env python3
"""xnitter 自测：先直连 X 验证取数，再本地起服务验证 RSS/HTML 契约。"""
from __future__ import annotations

import os
import re
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from xn_config import Config            # noqa: E402
from xn_http import Server              # noqa: E402

USER = os.environ.get("XNITTER_TEST_USER", "elonmusk")

OK = "PASS"
BAD = "FAIL"
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))
    print(f"  [{OK if cond else BAD}] {name}" + (f" — {detail}" if detail else ""))


def http_get(url: str, timeout: float = 40.0):
    req = urllib.request.Request(url, headers={
        "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, dict(resp.headers), resp.read()


def main() -> int:
    cfg = Config.from_env()
    cfg.port = int(os.environ.get("XNITTER_TEST_PORT", "18090"))

    print("== 1. 直连 X GraphQL ==")
    from xn_api import XClient
    client = XClient(cfg)
    started = time.time()
    try:
        page = client.user_timeline(USER)
        print(f"     取数耗时 {time.time() - started:.1f}s")
        check("拿到时间线", len(page.tweets) > 0, f"{len(page.tweets)} 条")
        if page.tweets:
            t = page.tweets[0]
            check("status id 是数字", t.status_id.isdigit(), t.status_id)
            check("有正文", bool(t.text), t.text[:60].replace("\n", " "))
            check("有作者 screen_name", bool(t.author.screen_name), t.author.screen_name)
            check("有发布时间", t.created_at is not None,
                  str(t.created_at))
            keys = [x.sort_key() for x in page.tweets]
            check("按时间新→旧", keys == sorted(keys, reverse=True),
                  f"首 {keys[0]} 末 {keys[-1]}")
            print(f"     最新一条: {t.created_at} / {t.author.screen_name} / "
                  f"{t.text[:70]!r}")
            check("可翻页游标", bool(page.bottom_cursor), page.bottom_cursor[:24])
        prof = client.user_by_screen_name(USER)
        check("用户资料", prof is not None and bool(prof.rest_id),
              f"rest_id={prof.rest_id if prof else None} name={prof.name if prof else None}")
    except Exception as exc:
        check("取数链路", False, f"{type(exc).__name__}: {exc}")
        return 1

    print("== 2. 本地起服务 ==")
    srv = Server(cfg)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.4)
    base = f"http://127.0.0.1:{cfg.port}"

    try:
        status, _headers, body = http_get(f"{base}/{USER}/rss")
        text = body.decode("utf-8", "replace")
        check("RSS HTTP 200", status == 200, str(status))
        check("RSS 有新→旧 item", "<item>" in text,
              f"{text.count('<item>')} 条")
        check("RSS 无 DOCTYPE", "<!DOCTYPE" not in text and "<!ENTITY" not in text)
        items = re.findall(r"<item>(.*?)</item>", text, re.S)
        if items:
            first = items[0]
            check("item 有 pubDate/link", "<pubDate>" in first
                  and bool(re.search(r"/status/\d+", first)))
            m = re.search(r"<pubDate>(.*?)</pubDate>", first)
            if m:
                from email.utils import parsedate_to_datetime
                try:
                    check("pubDate 可解析",
                          parsedate_to_datetime(m.group(1)) is not None, m.group(1))
                except Exception as exc:
                    check("pubDate 可解析", False, f"{exc} {m.group(1)}")
            # 插件判据
            from astrbot_like_check import rss_check
            ok, why = rss_check(text)
            check("插件 RSS 解析判据", ok, why)
            # 普通时间线接口不返回 media，带没带图仅作提示，不计入失败
            print(f"  [info] 时间线 RSS 里的媒体标记 {text.count('/pic/media/')} 处")

        status, _headers, html_body = http_get(f"{base}/{USER}")
        html_text = html_body.decode("utf-8", "replace")
        check("HTML HTTP 200", status == 200, str(status))
        check("HTML 含 timeline-item", "timeline-item" in html_text)
        check("HTML 含 tweet-content", "tweet-content" in html_text)
        check("HTML 含 tweet-date title",
              bool(re.search(r'<span class="tweet-date">\s*<a[^>]*title="', html_text)))
        check("HTML 状态链接可解析",
              bool(re.search(r'href="/(?P<u>[A-Za-z0-9_]+)/status(?:es)?/(?P<i>\d+)"',
                             html_text)))
        from astrbot_like_check import html_check
        ok, why = html_check(html_text)
        check("插件 HTML 解析判据", ok, why)

        # 媒体走 /media/rss（UserMedia 接口，返回的条目带封面）
        status, _headers, media_body = http_get(f"{base}/{USER}/media/rss")
        media_text = media_body.decode("utf-8", "replace")
        check("media RSS HTTP 200", status == 200, str(status))
        check("media RSS 含 /pic/media/", "/pic/media/" in media_text,
              f"{media_text.count('/pic/media/')} 处")
        from astrbot_like_check import rss_check
        ok, why = rss_check(media_text)
        check("media RSS 通过插件判据", ok, why)

        m = re.search(r'/pic/media/([^"<\s?]+)', media_text)
        if m:
            try:
                status, headers, blob = http_get(f"{base}/pic/media/{m.group(1)}")
                check("图片代理", status == 200 and len(blob) > 1000,
                      f"{len(blob)}B {headers.get('Content-Type')}")
            except Exception as exc:
                check("图片代理", False, str(exc))
        else:
            print("  [skip] media RSS 里没有图片链接，跳过图片代理测试")

        status, _headers, single = http_get(
            f"{base}/{page.tweets[0].url_user}/status/{page.tweets[0].status_id}")
        check("单条状态页", status == 200 and page.tweets[0].status_id.encode() in single,
              str(status))

        status, _headers, css = http_get(f"{base}/css/style.css")
        check("样式表", status == 200 and len(css) > 500, f"{len(css)}B")
    except urllib.error.HTTPError as exc:
        check("本地请求", False, f"HTTP {exc.code} {exc.read()[:200]!r}")
    finally:
        srv.shutdown()
        srv.server_close()

    failed = [r for r in results if not r[1]]
    print(f"\n== 结果: {len(results) - len(failed)}/{len(results)} 通过 ==")
    for name, _ok, detail in failed:
        print(f"  FAIL {name} — {detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
