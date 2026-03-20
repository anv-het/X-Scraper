"""
scrapers/async_fetcher.py
=========================
Async aiohttp-based GraphQL tweet fetcher.

Replaces the synchronous requests calls in auth_scraper.py with
fully async aiohttp requests.  Works with the SessionPool for
automatic session rotation and rate-limit handling.

Key design decisions:
  - count=5 per request (fast, small payload, less suspicious)
  - Since-ID filtering via Redis (skip tweets older than last seen)
  - Per-session rate-limit awareness (sleep until window resets)
  - Proxy support (session-paired)
  - Human-like jitter on all timings
  - DummyCookieJar — CRITICAL to prevent aiohttp from corrupting auth cookies
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from urllib.parse import quote

import aiohttp

from core.session_pool import SessionPool, SessionState
from core.proxy_manager import ProxyManager
from utils.text import clean_text, utc_twitter_to_ist, ist_now_str

log = logging.getLogger("xscraper")


# ── GraphQL constants ─────────────────────────────────────────────────────────

_FEATURES = {
    "rweb_tipjar_consumption_enabled": True,
    "responsive_web_graphql_exclude_directive_enabled": True,
    "verified_phone_label_enabled": False,
    "creator_subscriptions_tweet_preview_api_enabled": True,
    "responsive_web_graphql_timeline_navigation_enabled": True,
    "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
    "communities_web_enable_tweet_community_results_fetch": True,
    "c9s_tweet_anatomy_moderator_badge_enabled": True,
    "articles_preview_enabled": True,
    "responsive_web_edit_tweet_api_enabled": True,
    "graphql_is_translatable_rweb_tweet_is_translatable_enabled": True,
    "view_counts_everywhere_api_enabled": True,
    "longform_notetweets_consumption_enabled": True,
    "responsive_web_twitter_article_tweet_consumption_enabled": True,
    "tweet_awards_web_tipping_enabled": False,
    "creator_subscriptions_quote_tweet_preview_enabled": False,
    "freedom_of_speech_not_reach_fetch_enabled": True,
    "standardized_nudges_misinfo": True,
    "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": True,
    "rweb_video_timestamps_enabled": True,
    "longform_notetweets_rich_text_read_enabled": True,
    "longform_notetweets_inline_media_enabled": True,
    "responsive_web_enhance_cards_enabled": False,
}

_USER_FEATURES = {
    "hidden_profile_likes_enabled": True,
    "hidden_profile_subscriptions_enabled": True,
    "rweb_tipjar_consumption_enabled": True,
    "responsive_web_graphql_exclude_directive_enabled": True,
    "verified_phone_label_enabled": False,
    "subscriptions_verification_info_is_identity_verified_enabled": True,
    "subscriptions_verification_info_verified_since_enabled": True,
    "highlights_tweets_tab_ui_enabled": True,
    "responsive_web_twitter_article_notes_tab_enabled": True,
    "creator_subscriptions_tweet_preview_api_enabled": True,
    "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
    "responsive_web_graphql_timeline_navigation_enabled": True,
}

_FEATURES_JSON = json.dumps(_FEATURES)
_USER_FEATURES_JSON = json.dumps(_USER_FEATURES)


# ── User-ID cache ────────────────────────────────────────────────────────────
_user_id_cache: dict[str, str] = {}


# ── Core async fetcher ────────────────────────────────────────────────────────

class AsyncFetcher:
    """
    Async GraphQL tweet fetcher using aiohttp + session pool.

    Usage:
        async with AsyncFetcher(pool) as fetcher:
            tweets = await fetcher.fetch_latest("BBCWorld", since_id="12345")
    """

    def __init__(
        self,
        pool: SessionPool,
        http_timeout: int = 20,
        tweet_count: int = 5,
        proxy_manager: ProxyManager | None = None,
    ):
        self.pool = pool
        self.timeout = aiohttp.ClientTimeout(total=http_timeout)
        self.tweet_count = tweet_count
        self._http: aiohttp.ClientSession | None = None
        self.proxy_mgr = proxy_manager

    async def __aenter__(self):
        # IMPORTANT: DummyCookieJar prevents aiohttp from storing/sending
        # response cookies automatically. We manage cookies ourselves via
        # the session.headers() Cookie header — aiohttp's auto-cookie
        # handling would corrupt our auth cookies on the 2nd+ request.
        self._http = aiohttp.ClientSession(
            timeout=self.timeout,
            cookie_jar=aiohttp.DummyCookieJar(),
        )
        return self

    async def __aexit__(self, *exc):
        if self._http:
            await self._http.close()

    # ── HTTP helper: proxy → direct fallback ──────────────────────────────

    async def _do_get(self, url: str, session: SessionState):
        """
        GET *url* using *session*.

        Proxy strategy (via ProxyManager):
          1.  Ask ProxyManager for the best available proxy.
          2.  If a proxy is returned → try through proxy.
          3.  If the proxy fails (TCP/connect error) → report failure to
              ProxyManager (auto-bans after threshold) and retry direct.
          4.  If ProxyManager returns None (disabled / all banned) → go direct.

        Result: scraping NEVER stops. Banned proxies auto-recover after cooldown.
        """
        proxy = None
        if self.proxy_mgr:
            proxy = self.proxy_mgr.get_proxy()

        if proxy:
            t0 = time.time()
            try:
                resp = await self._http.get(url, headers=session.headers(), proxy=proxy)
                # Success — report to proxy manager
                latency = time.time() - t0
                self.proxy_mgr.report_success(proxy, latency)
                return resp
            except (aiohttp.ClientHttpProxyError,) as exc:
                # Proxy explicitly rejected (e.g. 403 Forbidden from Bright Data)
                self.proxy_mgr.report_ban(proxy, f"{type(exc).__name__}: {exc}")
                log.warning(
                    "[proxy] %s REJECTED request — banned.  Falling back to direct.",
                    proxy.split("@")[-1] if "@" in proxy else proxy,
                )
            except (aiohttp.ClientProxyConnectionError,
                    aiohttp.ClientConnectorError,
                    aiohttp.ClientOSError,
                    OSError) as exc:
                # Proxy TCP-level failure
                self.proxy_mgr.report_failure(proxy, f"{type(exc).__name__}")
                log.warning(
                    "[proxy] %s FAILED (%s) — trying direct.",
                    proxy.split("@")[-1] if "@" in proxy else proxy,
                    type(exc).__name__,
                )
            # Fall through to direct attempt below

        # Direct (no proxy)
        return await self._http.get(url, headers=session.headers())

    # ── Resolve user ID ───────────────────────────────────────────────────

    async def resolve_user_id(self, screen_name: str) -> str | None:
        """Resolve @handle → numeric user_id (cached in memory)."""
        if screen_name in _user_id_cache:
            return _user_id_cache[screen_name]

        session = await self.pool.get_session()
        if not session:
            return None

        qid = self.pool.get_query_id("UserByScreenName")
        variables = json.dumps({"screen_name": screen_name, "withSafetyModeUserFields": True})
        features = json.dumps(_USER_FEATURES)
        url = (
            f"https://x.com/i/api/graphql/{qid}/UserByScreenName"
            f"?variables={quote(variables)}&features={quote(features)}"
        )

        for attempt in range(2):
            await self._respect_rate_limit(session)
            try:
                async with await self._do_get(url, session) as resp:
                    session.update_rate_headers(dict(resp.headers))

                    if resp.status == 200:
                        data = await resp.json()
                        result = data["data"]["user"]["result"]
                        uid = result.get("id_str") or result.get("rest_id")
                        if uid:
                            _user_id_cache[screen_name] = uid
                            log.info("Resolved @%s → userId=%s", screen_name, uid)
                            await self.pool.report_success(session)
                            return uid

                    if resp.status == 429:
                        wait = self._parse_rate_reset(dict(resp.headers))
                        await self.pool.report_rate_limit(session, wait)
                        session = await self.pool.get_session()
                        if not session:
                            return None
                        continue

                    log.error(
                        "UserByScreenName(@%s) HTTP %d: %s",
                        screen_name, resp.status, (await resp.text())[:200],
                    )
                    await self.pool.report_error(session, f"HTTP {resp.status}")
                    return None

            except asyncio.CancelledError:
                raise
            except Exception as e:
                err_msg = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
                log.error("UserByScreenName(@%s) error: %s", screen_name, err_msg)
                await self.pool.report_error(session, err_msg)
                return None

        return None

    # ── Fetch latest tweets ───────────────────────────────────────────────

    async def fetch_latest(
        self,
        account: str,
        since_id: str | None = None,
        max_pages: int = 1,
        preferred_session: str | None = None,
    ) -> list[dict]:
        """
        Fetch the latest tweets for @account.

        Returns list of formatted tweet dicts:
            {text, date, time, displayTime, tweetUrl, scraped_at, tweet_id}
        """
        user_id = await self.resolve_user_id(account)
        if not user_id:
            return []

        all_tweets: list[dict] = []
        cursor: str | None = None
        hit_since_id = False

        for page in range(max_pages):
            session = await self.pool.get_session(preferred_session)
            if not session:
                log.error("[fetch] No session available for @%s", account)
                break

            raw_tweets, next_cursor = await self._fetch_page(
                session, user_id, account, cursor,
            )

            if not raw_tweets:
                await self.pool.report_empty(session, account)
                break

            await self.pool.report_success(session)

            for raw in raw_tweets:
                tweet_id = raw["id"]

                if since_id and int(tweet_id) <= int(since_id):
                    hit_since_id = True
                    break

                ist = utc_twitter_to_ist(raw["created_at"])
                sn = raw.get("screen_name", account)
                tweet = {
                    "text": clean_text(raw["text"]),
                    "date": ist["date"],
                    "time": ist["time"],
                    "displayTime": ist["display"],
                    "tweetUrl": f"https://x.com/{sn}/status/{tweet_id}",
                    "scraped_at": ist_now_str(),
                    "tweet_id": tweet_id,
                }
                all_tweets.append(tweet)

            if hit_since_id:
                break
            if not next_cursor:
                break
            cursor = next_cursor

            # Jitter between pages
            await asyncio.sleep(random.uniform(1.0, 2.5))

        return all_tweets

    # ── Internal: fetch one page ──────────────────────────────────────────

    async def _fetch_page(
        self,
        session: SessionState,
        user_id: str,
        screen_name: str,
        cursor: str | None,
    ) -> tuple[list[dict], str | None]:
        """Fetch one page of tweets via GraphQL. Returns (tweets, next_cursor)."""

        qid = self.pool.get_query_id("UserTweets")
        variables: dict = {
            "userId": user_id,
            "count": self.tweet_count,
            "includePromotedContent": False,
            "withQuotedTweets": True,
            "withVoice": True,
            "withV2Timeline": True,
        }
        if cursor:
            variables["cursor"] = cursor

        url = (
            f"https://x.com/i/api/graphql/{qid}/UserTweets"
            f"?variables={quote(json.dumps(variables))}"
            f"&features={quote(json.dumps(_FEATURES))}"
        )

        log.debug("[fetch] @%s URL: %s", screen_name, url[:200])

        await self._respect_rate_limit(session)

        for attempt in range(2):
            try:
                async with await self._do_get(url, session) as resp:
                    session.update_rate_headers(dict(resp.headers))

                    if resp.status == 200:
                        data = await resp.json()
                        return self._parse_timeline(data, screen_name)

                    if resp.status == 429:
                        wait = self._parse_rate_reset(dict(resp.headers))
                        await self.pool.report_rate_limit(session, wait)
                        session = await self.pool.get_session()
                        if not session:
                            return [], None
                        await self._respect_rate_limit(session)
                        continue

                    if resp.status == 403:
                        body = (await resp.text())[:300]
                        log.warning(
                            "@%s page HTTP 403 — session or query IDs may be expired. "
                            "Re-run the original main.py with USE_AUTH_API=true to re-login. "
                            "Response: %s",
                            screen_name, body,
                        )
                        await self.pool.report_error(session, "HTTP 403 — session expired?")
                        return [], None

                    if resp.status >= 500:
                        wait = random.uniform(5, 15)
                        log.warning(
                            "@%s page HTTP %d — retrying in %.0fs",
                            screen_name, resp.status, wait,
                        )
                        await asyncio.sleep(wait)
                        continue

                    log.error(
                        "@%s page HTTP %d: %s",
                        screen_name, resp.status, (await resp.text())[:200],
                    )
                    await self.pool.report_error(session, f"HTTP {resp.status}")
                    return [], None

            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.error("@%s fetch error: %s: %s", screen_name, type(e).__name__, e)
                await self.pool.report_error(session, f"{type(e).__name__}: {e}")
                return [], None

        return [], None

    # ── Parse GraphQL timeline response ───────────────────────────────────

    @staticmethod
    def _parse_timeline(data: dict, screen_name: str) -> tuple[list[dict], str | None]:
        """Extract tweets and cursor from GraphQL UserTweets response."""
        tweets: list[dict] = []
        next_cursor: str | None = None

        try:
            user_result = data["data"]["user"]["result"]
            tl_wrapper = user_result.get("timeline_v2") or user_result.get("timeline") or {}
            timeline = tl_wrapper.get("timeline", {})
            instructions = timeline.get("instructions", [])

            for instruction in instructions:
                for entry in instruction.get("entries", []):
                    entry_id = entry.get("entryId", "")

                    if "cursor-bottom" in entry_id:
                        content = entry.get("content", {})
                        if content.get("cursorType") == "Bottom":
                            next_cursor = content.get("value")
                        continue

                    content = entry.get("content", {})
                    item_content = content.get("itemContent", {})
                    tw_result = item_content.get("tweet_results", {}).get("result", {})

                    if tw_result.get("__typename") == "TweetWithVisibilityResults":
                        tw_result = tw_result.get("tweet", tw_result)

                    legacy = tw_result.get("legacy", {})
                    if not legacy:
                        continue

                    tweet_id = legacy.get("id_str", "")
                    if not tweet_id:
                        continue

                    sn = (
                        tw_result.get("core", {})
                        .get("user_results", {})
                        .get("result", {})
                        .get("legacy", {})
                        .get("screen_name", "")
                    ) or screen_name

                    tweets.append({
                        "id": tweet_id,
                        "text": legacy.get("full_text", legacy.get("text", "")),
                        "created_at": legacy.get("created_at", ""),
                        "screen_name": sn,
                    })

        except (KeyError, TypeError) as e:
            log.warning("Parse error for @%s: %s", screen_name, e)

        return tweets, next_cursor

    # ── Rate-limit helpers ────────────────────────────────────────────────

    @staticmethod
    async def _respect_rate_limit(session: SessionState) -> None:
        """If session rate window is nearly exhausted, sleep until reset."""
        if session.rate_remaining <= 2 and session.rate_reset_at > time.time():
            wait = session.rate_reset_at - time.time() + random.uniform(3, 8)
            log.warning(
                "[rate] Session '%s' nearly exhausted (%d left) — sleeping %.0fs",
                session.name, session.rate_remaining, wait,
            )
            await asyncio.sleep(wait)
            session.rate_remaining = 999

    @staticmethod
    def _parse_rate_reset(headers: dict) -> float:
        """Parse x-rate-limit-reset → seconds until reset."""
        try:
            reset_at = float(headers.get("x-rate-limit-reset", 0))
            return max(reset_at - time.time(), 60)
        except (ValueError, TypeError):
            return 900
