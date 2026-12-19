#!/usr/bin/env python3
"""xnitter 配置：全部走环境变量，systemd 里用 EnvironmentFile 或 Environment 传入。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

# X web 端公开的 Bearer token（前端 JS 里硬编码的那个，不是用户凭据）。
DEFAULT_BEARER = (
    "AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs"
    "%3D1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"
)
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8090

    # 站点对外域名，用于生成绝对链接（RSS 必须给绝对 URL）。
    # 部署时用 XNITTER_BASE_URL 覆盖，例如 https://nitter.example.com。
    base_url: str = "http://127.0.0.1:8090"
    instance_name: str = "xnitter"

    bearer: str = DEFAULT_BEARER
    user_agent: str = DEFAULT_UA
    # X 登录态 Cookie：至少含 auth_token 与 ct0（见 README「X 登录凭据」）。
    # 自 2026-12-11 起 X 不再接受纯伪造的 cookie，必须配置真实凭据。
    cookie: str = ""
    csrf: str = ""

    timeout: float = 15.0
    retries: int = 2
    retry_delay: float = 1.5

    # 缓存
    cache_ttl: float = 60.0
    cache_max: int = 512

    # 抓取条数（也是单页条目上限）
    page_size: int = 20
    # 单次 RSS 输出条数上限
    rss_max_items: int = 25
    # 作者媒体代理的字节上限
    media_max_bytes: int = 8 * 1024 * 1024

    # 静态资源版本号，仅用于缓存击穿
    version: str = "1.0.0"
    log_level: str = "INFO"
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "Config":
        cfg = cls()
        cfg.host = os.environ.get("XNITTER_HOST", cfg.host).strip() or cfg.host
        cfg.port = _env_int("XNITTER_PORT", cfg.port)
        cfg.base_url = (os.environ.get("XNITTER_BASE_URL", cfg.base_url)
                        .strip().rstrip("/")) or cfg.base_url
        cfg.instance_name = os.environ.get("XNITTER_NAME", cfg.instance_name).strip()
        cfg.bearer = os.environ.get("XNITTER_BEARER", cfg.bearer).strip() or cfg.bearer
        cfg.user_agent = os.environ.get("XNITTER_UA", cfg.user_agent).strip()
        cfg.cookie = os.environ.get("XNITTER_COOKIE", "").strip()
        cfg.csrf = os.environ.get("XNITTER_CSRF", "").strip()
        cfg.timeout = _env_float("XNITTER_TIMEOUT", cfg.timeout)
        cfg.retries = _env_int("XNITTER_RETRIES", cfg.retries)
        cfg.retry_delay = _env_float("XNITTER_RETRY_DELAY", cfg.retry_delay)
        cfg.cache_ttl = _env_float("XNITTER_CACHE_TTL", cfg.cache_ttl)
        cfg.cache_max = _env_int("XNITTER_CACHE_MAX", cfg.cache_max)
        cfg.page_size = _env_int("XNITTER_PAGE_SIZE", cfg.page_size)
        cfg.rss_max_items = _env_int("XNITTER_RSS_MAX_ITEMS", cfg.rss_max_items)
        cfg.media_max_bytes = _env_int("XNITTER_MEDIA_MAX_BYTES", cfg.media_max_bytes)
        cfg.log_level = os.environ.get("XNITTER_LOG_LEVEL", cfg.log_level).upper()

        # 未配置时用全零占位，让进程仍能启动；此时 X 会返回 401/32。
        if not cfg.cookie:
            cfg.cookie = "auth_token=" + "0" * 40 + "; ct0=" + "0" * 160
        if not cfg.csrf:
            ct0 = ""
            for part in cfg.cookie.split(";"):
                part = part.strip()
                if part.startswith("ct0="):
                    ct0 = part[4:]
            cfg.csrf = ct0 or ("0" * 160)
        return cfg
