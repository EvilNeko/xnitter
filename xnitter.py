#!/usr/bin/env python3
"""xnitter —— 极简 Nitter 兼容实例。

只用 Python 标准库，对外提供 AstrBot 插件 astrbot_plugin_nitter_tweets 需要的
Nitter 接口（RSS + HTML），数据来自 X 自己的 GraphQL 接口。

设计要点
- 不需要登录凭据：X 的 GraphQL 对「格式合法的假 cookie」放行，因此不存在凭据过期问题。
- 单进程、无第三方依赖、内存缓存有限流，避免触发 X 的风控。
- 对外只监听回环地址，由 nginx 反代出去。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from xn_config import Config  # noqa: E402
from xn_http import Server    # noqa: E402


def main() -> int:
    cfg = Config.from_env()
    server = Server(cfg)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
