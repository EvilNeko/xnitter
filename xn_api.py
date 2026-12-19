#!/usr/bin/env python3
"""xnitter 的数据源：X 自己的 Web GraphQL 接口（POST + 登录态 cookie）。

为什么不复用 nitter：nitter 上游已停止开发、二进制被 X 拦截。这里换用 X 的
Web GraphQL 接口。2026-12-11 起 X 不再接受伪造 cookie，必须提供专用账号的
auth_token + ct0（环境变量 XNITTER_COOKIE），否则会返回 401 / code 32。
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from typing import Any

from xn_config import Config
from xn_parse import Author, Page, Tweet, parse_page, parse_user_page

log = logging.getLogger("xnitter.api")

# queryId 会随 X 发版变化。这些值来自社区维护的公开表
# （fa0311/twitter-openapi 的 placeholder.json），失效时换新的即可。
OPERATIONS = {
    "UserByScreenName": "IGgvgiOx4QZndDHuD3x9TQ",
    "UserByRestId": "s1S5o4jBN7JR1pEhNc1IvA",
    "UserTweets": "36rb3Xj3iJ64Q-9wKDjCcQ",
    "UserMedia": "9EovraBTXJYGSEQXZqlLmQ",
    "UserTweetsAndReplies": "D5eKzDa5ZoJuC1TCeAXbWA",
    "SearchTimeline": "Yw6L66Pw54NHKuq4Dp7b4Q",
    "TweetResultByRestId": "tCVRZ3WCvoj0BVO7BKnL-Q",
}

# SearchTimeline 的 features（X 要求变量定义齐全，缺了会 GRAPHQL_VALIDATION_FAILED）
SEARCH_FEATURES = {
    "rweb_video_timestamps_enabled": True,
    "longform_notetweets_consumption_enabled": True,
    "responsive_web_twitter_article_tweet_consumption_enabled": True,
    "longform_notetweets_rich_text_read_enabled": True,
    "longform_notetweets_inline_media_enabled": True,
    "rweb_tipjar_consumption_enabled": True,
    "responsive_web_graphql_exclude_directive_enabled": True,
    "verified_phone_label_enabled": False,
    "creator_subscriptions_tweet_preview_api_enabled": True,
    "responsive_web_graphql_timeline_navigation_enabled": True,
    "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
    "tweetypie_unmention_optimization_enabled": True,
    "responsive_web_edit_tweet_api_enabled": True,
    "graphql_is_translatable_rweb_tweet_is_translatable_enabled": True,
    "view_counts_everywhere_api_enabled": True,
    "freedom_of_speech_not_reach_fetch_enabled": True,
    "standardized_nudges_misinfo": True,
    "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": True,
    "interactive_text_enabled": True,
    "responsive_web_text_conversations_enabled": False,
    "longform_notetweets_richtext_consumption_enabled": True,
    "responsive_web_enhance_cards_enabled": False,
    "premium_content_api_read_enabled": False,
    "responsive_web_grok_analyze_button_fetch_trends_enabled": False,
    "responsive_web_grok_analyze_post_followups_enabled": False,
    "responsive_web_jetfuel_frame": False,
    "responsive_web_grok_share_attachment_enabled": False,
    "responsive_web_grok_annotations_enabled": False,
    "articles_preview_enabled": True,
    "responsive_web_grok_community_note_auto_translation_is_enabled": False,
    "c9s_tweet_anatomy_moderator_badge_enabled": True,
    "responsive_web_twitter_article_notes_tab_enabled": True,
    "communities_web_enable_tweet_community_results_fetch": True,
    "responsive_web_edited_badges_enabled": True,
    "responsive_web_grok_image_annotation_enabled": False,
    "rweb_video_screen_enabled": False,
    "creator_subscriptions_quote_tweet_preview_enabled": False,
    "profile_label_improvements_pcf_label_in_post_enabled": False,
}

USER_FEATURES = {
    "hidden_profile_subscriptions_enabled": True,
    "rweb_tipjar_consumption_enabled": True,
    "responsive_web_graphql_exclude_directive_enabled": True,
    "verified_phone_label_enabled": False,
    "subscriptions_verification_info_is_identity_verified_enabled": True,
    "subscriptions_verification_info_verified_since_enabled": True,
    "highlights_tweets_tab_ui_enabled": True,
    "responsive_web_twitter_article_notes_tab_enabled": True,
    "subscriptions_feature_can_gift_premium": True,
    "creator_subscriptions_tweet_preview_api_enabled": True,
    "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
    "responsive_web_graphql_timeline_navigation_enabled": True,
}

TWEET_FEATURES = {
    "creator_subscriptions_tweet_preview_api_enabled": True,
    "tweetypie_unmention_optimization_enabled": True,
    "responsive_web_edit_tweet_api_enabled": True,
    "graphql_is_translatable_rweb_tweet_is_translatable_enabled": True,
    "view_counts_everywhere_api_enabled": True,
    "longform_notetweets_consumption_enabled": True,
    "responsive_web_twitter_article_tweet_consumption_enabled": True,
    "longform_notetweets_rich_text_read_enabled": True,
    "longform_notetweets_inline_media_enabled": True,
    "responsive_web_graphql_exclude_directive_enabled": True,
    "verified_phone_label_enabled": False,
    "freedom_of_speech_not_reach_fetch_enabled": True,
    "standardized_nudges_misinfo": True,
    "responsive_web_graphql_timeline_navigation_enabled": True,
    "responsive_web_media_download_video_enabled": False,
    "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": True,
}

BASE = "https://x.com/i/api/graphql"


class XError(RuntimeError):
    def __init__(self, message: str, status: int = 0, retryable: bool = True):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class _Cache:
    def __init__(self, ttl: float, maxsize: int):
        self.ttl = ttl
        self.maxsize = maxsize
        self._data: "OrderedDict[str, tuple[float, Any]]" = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> Any:
        with self._lock:
            hit = self._data.get(key)
            if hit is None:
                return None
            stamp, value = hit
            if self.ttl > 0 and time.time() - stamp > self.ttl:
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return value

    def put(self, key: str, value: Any) -> None:
        with self._lock:
            self._data[key] = (time.time(), value)
            self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)


class XClient:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.cache = _Cache(cfg.cache_ttl, cfg.cache_max)
        self._lock = threading.Lock()
        self._last_call = 0.0
        self._min_interval = 0.4
        self._opener = urllib.request.build_opener()
        if "auth_token=" + "0" * 40 in cfg.cookie:
            log.warning("未配置 X 登录 Cookie（XNITTER_COOKIE）：X 会返回 401/32，"
                        "请按 README 配置 auth_token 与 ct0")

    # ------------------------------------------------------------ HTTP

    def _headers(self) -> dict:
        return {
            "authorization": "Bearer " + self.cfg.bearer,
            "cookie": self.cfg.cookie,
            "x-csrf-token": self.cfg.csrf,
            "x-twitter-active-user": "yes",
            "x-twitter-auth-type": "OAuth2Session",
            "x-twitter-client-language": "en",
            "content-type": "application/json",
            "accept": "*/*",
            "accept-language": "en-US,en;q=0.9",
            "user-agent": self.cfg.user_agent,
            "referer": "https://x.com/",
            "origin": "https://x.com",
        }

    def _throttle(self) -> None:
        with self._lock:
            wait = self._min_interval - (time.time() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.time()

    def graphql(self, op: str, variables: dict, features: dict,
                field_toggles: dict | None = None) -> dict:
        qid = OPERATIONS.get(op)
        if not qid:
            raise XError("unknown operation " + op, retryable=False)
        url = f"{BASE}/{qid}/{op}"
        body = {
            "variables": variables,
            "features": features,
            "fieldToggles": field_toggles or {},
        }
        payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
        last: Exception | None = None
        for attempt in range(self.cfg.retries + 1):
            self._throttle()
            req = urllib.request.Request(url, data=payload, method="POST",
                                         headers=self._headers())
            try:
                with self._opener.open(req, timeout=self.cfg.timeout) as resp:
                    raw = resp.read()
                return json.loads(raw.decode("utf-8", "replace")) if raw else {}
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", "replace")[:300]
                except Exception:
                    pass
                retryable = exc.code in (408, 429, 500, 502, 503, 504)
                last = XError(f"HTTP {exc.code} from {op}: {detail}",
                              status=exc.code, retryable=retryable)
                if not retryable:
                    raise last
            except Exception as exc:  # 网络层错误，可重试
                last = XError(f"{type(exc).__name__} on {op}: {exc}", retryable=True)
            if attempt < self.cfg.retries:
                time.sleep(self.cfg.retry_delay * (attempt + 1))
        assert last is not None
        raise last

    # ------------------------------------------------------------ 用户

    def user_by_screen_name(self, screen_name: str) -> Author | None:
        key = "user:" + screen_name.lower()
        cached = self.cache.get(key)
        if cached is not None:
            return cached or None
        author: Author | None = None
        try:
            data = self.graphql("UserByScreenName", {"screen_name": screen_name},
                                USER_FEATURES)
            page = parse_user_page(data, screen_name)
            author = page.profile
        except XError as exc:
            log.warning("UserByScreenName(%s) 失败: %s", screen_name, exc)
        if author is None or not author.rest_id:
            author = self._user_via_fxtwitter(screen_name) or author
        if author is not None and not author.screen_name:
            author.screen_name = screen_name
        self.cache.put(key, author or False)
        return author

    def _user_via_fxtwitter(self, screen_name: str) -> Author | None:
        """兜底：fxtwitter 的用户信息接口，零依赖且不需要任何密钥。"""
        url = "https://api.fxtwitter.com/" + urllib.parse.quote(screen_name)
        req = urllib.request.Request(url, headers={
            "user-agent": self.cfg.user_agent, "accept": "application/json"})
        try:
            with self._opener.open(req, timeout=self.cfg.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:
            log.warning("fxtwitter 兜底失败(%s): %s", screen_name, exc)
            return None
        user = data.get("user") if isinstance(data, dict) else None
        if not isinstance(user, dict):
            return None
        return Author(
            rest_id=str(user.get("id") or ""),
            screen_name=str(user.get("screen_name") or screen_name),
            name=str(user.get("name") or ""),
            avatar=str(user.get("avatar_url") or ""),
            description=str(user.get("description") or ""),
            followers=int(user.get("followers") or 0),
            following=int(user.get("following") or 0),
            location=str(user.get("location") or ""),
            created_at=str(user.get("joined") or ""),
        )

    def rest_id_of(self, screen_name: str) -> str:
        author = self.user_by_screen_name(screen_name)
        return author.rest_id if author else ""

    # ------------------------------------------------------------ 时间线

    def user_timeline(self, screen_name: str, cursor: str = "",
                      replies: bool = False) -> Page:
        author = self.user_by_screen_name(screen_name)
        if author is None or not author.rest_id:
            raise XError(f"无法解析用户 {screen_name}", status=404, retryable=False)

        # from: 搜索是唯一稳定保持时间序的通道（UserTweets 返回的是精选流）。
        raw_query = f"from:{screen_name}"
        if replies:
            raw_query = f"from:{screen_name} include:nativeretweets"
        variables = {
            "rawQuery": raw_query,
            "count": max(20, self.cfg.page_size),
            "querySource": "typed_query",
            "product": "Latest",
        }
        if cursor:
            variables["cursor"] = cursor
        key = f"tl:{screen_name.lower()}:{cursor}:{int(replies)}"
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        data = self.graphql("SearchTimeline", variables, SEARCH_FEATURES)
        page = parse_page(data)
        if not page.tweets and not cursor:
            # 搜索通道偶发空结果时，退一步用 UserMedia（也是时间序）。
            page = self._fallback_media_timeline(author.rest_id)
        for tweet in page.tweets:
            if not tweet.author.screen_name:
                tweet.author = author
            if not tweet.permalink_user:
                tweet.permalink_user = tweet.author.screen_name or screen_name
        page.profile = author
        self.cache.put(key, page)
        return page

    def user_media(self, screen_name: str, cursor: str = "") -> Page:
        author = self.user_by_screen_name(screen_name)
        if author is None or not author.rest_id:
            raise XError(f"无法解析用户 {screen_name}", status=404, retryable=False)
        key = f"media:{screen_name.lower()}:{cursor}"
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        variables = {"userId": author.rest_id, "count": max(20, self.cfg.page_size),
                     "includePromotedContent": False, "withClientEventToken": False,
                     "withBirdwatchNotes": False, "withVoice": True}
        if cursor:
            variables["cursor"] = cursor
        data = self.graphql("UserMedia", variables, TWEET_FEATURES)
        page = parse_page(data)
        page.profile = author
        self.cache.put(key, page)
        return page

    def _fallback_media_timeline(self, rest_id: str) -> Page:
        try:
            data = self.graphql("UserMedia", {
                "userId": rest_id, "count": max(20, self.cfg.page_size),
                "includePromotedContent": False, "withClientEventToken": False,
                "withBirdwatchNotes": False, "withVoice": True,
            }, TWEET_FEATURES)
            return parse_page(data)
        except XError as exc:
            log.warning("UserMedia 兜底失败: %s", exc)
            return Page()

    def search(self, query: str, cursor: str = "", product: str = "Latest") -> Page:
        key = f"search:{query}:{cursor}:{product}"
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        variables = {"rawQuery": query, "count": max(20, self.cfg.page_size),
                     "querySource": "typed_query", "product": product}
        if cursor:
            variables["cursor"] = cursor
        data = self.graphql("SearchTimeline", variables, SEARCH_FEATURES)
        page = parse_page(data)
        self.cache.put(key, page)
        return page

    def tweet_by_id(self, status_id: str) -> Tweet | None:
        key = "tweet:" + status_id
        cached = self.cache.get(key)
        if cached is not None:
            return cached or None
        tweet: Tweet | None = None
        try:
            data = self.graphql("TweetResultByRestId",
                                {"tweetId": status_id, "withCommunity": False,
                                 "includePromotedContent": False, "withVoice": True},
                                TWEET_FEATURES)
            result = ((data.get("data") or {}).get("tweetResult") or {}).get("result")
            from xn_parse import _tweet_from  # 内部函数，保持单点实现
            tweet = _tweet_from(result or {})
        except XError as exc:
            log.warning("TweetResultByRestId(%s) 失败: %s", status_id, exc)
        self.cache.put(key, tweet or False)
        return tweet
