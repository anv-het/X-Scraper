"""
auth_scraper.py
===============
Authenticated GraphQL-based tweet fetcher.

This module is the auth counterpart to x_scraper.py.
It uses a saved session (session.json) to call X's internal
UserTweets GraphQL endpoint directly — no browser needed per
scrape cycle, giving access to full tweet history (not limited
to the last 2 days like guest DOM scraping).

Public API used by main.py
--------------------------
    ensure_session(cfg)  → dict          load or login and return session
    scrape_account_api(account, conn, scraped_urls, cfg) → list[dict]
"""

from __future__ import annotations

import json
import html
import os
import random
import re
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote

import requests

from logger import get_logger
from dedup import mark_url_scraped

log = get_logger()


def _pick_proxy_dict(cfg) -> dict | None:
    """Return a requests-compatible proxy dict from cfg, or None."""
    if not getattr(cfg, "PROXY_ENABLED", False):
        return None
    proxies_list = getattr(cfg, "PROXIES", [])
    if not proxies_list:
        return None
    import random as _rnd
    proxy_url = _rnd.choice(proxies_list)
    log.debug("API request via proxy: %s", proxy_url)
    return {"http": proxy_url, "https": proxy_url}


def _request_with_proxy_fallback(url: str, headers: dict, cfg, timeout: int = 20):
    """
    Try GET request through each proxy in random order, then fall back to
    direct (no proxy) if all proxies fail.  Returns the response object.
    Raises the last exception only if *every* attempt (including direct) fails.
    """
    import random as _rnd

    proxy_urls: list[str | None] = []
    if getattr(cfg, "PROXY_ENABLED", False) and getattr(cfg, "PROXIES", []):
        shuffled = list(cfg.PROXIES)
        _rnd.shuffle(shuffled)
        proxy_urls.extend(shuffled)
    proxy_urls.append(None)  # direct — always the last fallback

    last_exc: Exception | None = None
    for proxy_url in proxy_urls:
        proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
        label = proxy_url or "direct"
        try:
            resp = requests.get(url, headers=headers, timeout=timeout, proxies=proxies)
            return resp
        except Exception as e:
            log.warning("Request via %s failed: %s — trying next …", label, str(e)[:120])
            last_exc = e

    raise last_exc  # all attempts exhausted

# ── IST ───────────────────────────────────────────────────────────────────────
IST = timezone(timedelta(hours=5, minutes=30))


def _utc_twitter_to_ist(created_at: str) -> dict:
    """
    Parse Twitter's created_at format: 'Tue Feb 24 08:08:46 +0000 2026'
    Returns {"date": "24-Feb-2026", "time": "01:38:46 PM IST", "display": "Feb 24"}
    """
    if not created_at:
        return {"date": "", "time": "", "display": ""}
    try:
        dt = datetime.strptime(created_at, "%a %b %d %H:%M:%S +0000 %Y")
        dt = dt.replace(tzinfo=timezone.utc).astimezone(IST)
        now_year = datetime.now(IST).year
        display = dt.strftime("%b %-d") if os.name != "nt" else dt.strftime("%b %d").lstrip("0")
        # On Windows strftime doesn't support %-d; strip leading zero manually
        month_day = dt.strftime("%b %d")
        day_no_zero = month_day.split()[1].lstrip("0") or "0"
        display = f"{month_day.split()[0]} {day_no_zero}"
        if dt.year != now_year:
            display = f"{display}, {dt.year}"
        return {
            "date": dt.strftime("%d-%b-%Y"),
            "time": dt.strftime("%I:%M:%S %p IST"),
            "display": display,
        }
    except Exception:
        return {"date": "", "time": "", "display": ""}


def _ist_now_str() -> str:
    return datetime.now(IST).strftime("%d-%b-%Y %I:%M:%S %p IST")


def _clean_text(text: str) -> str:
    """
    Normalize tweet text:
    - Decode residual HTML entities (e.g. &amp; → &)
    - Strip invisible Unicode bidirectional/format control characters
      (Twitter embeds U+2068/U+2069 around names which garble the text)
    - Normalize line endings and collapse excess blank lines
    - Strip leading/trailing whitespace
    """
    if not text:
        return text
    text = html.unescape(text)
    text = re.sub(r'[\u200b-\u200d\u200e\u200f\u202a-\u202f\u2060-\u206f\ufeff]', '', text)
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    text = re.sub(r'\n{3,}', '\n\n', text)
    text = re.sub(r'[ \t]{2,}', ' ', text)
    return text.strip()


class RateLimitError(Exception):
    """Raised when X's API returns 429 and the rate-limit window is too far away."""


# ── Module-level rate-limit state ─────────────────────────────────────────────
# Shared by _resolve_user_id and _fetch_page so every endpoint on the same
# auth token respects the same x-rate-limit window.
_rate_state: dict = {
    "reset_at": 0.0,    # Unix epoch when the current window expires
    "remaining": 999,   # Requests left in the current window
}


def _update_rate_state(resp) -> None:
    """
    Parse x-rate-limit-remaining / x-rate-limit-reset from a 200 response
    and update the global window tracker.
    """
    try:
        remaining = int(resp.headers.get("x-rate-limit-remaining", 999))
        reset_at  = float(resp.headers.get("x-rate-limit-reset", 0))
        _rate_state["remaining"] = remaining
        if reset_at:
            _rate_state["reset_at"] = reset_at
    except (ValueError, TypeError):
        pass


def _wait_if_rate_limited(label: str) -> None:
    """
    Called BEFORE every API request.  If our local counter says the window
    is nearly exhausted and it hasn't reset yet, sleep until it does — so
    we never even send a request we know will be rejected.
    """
    now = time.time()
    reset = _rate_state["reset_at"]
    remaining = _rate_state["remaining"]
    if reset > now and remaining <= 2:
        wait = reset - now + random.uniform(5, 12)
        log.warning(
            "[%s] Only %d requests left in window — sleeping %.0fs until reset …",
            label, remaining, wait,
        )
        time.sleep(wait)
        _rate_state["remaining"] = 999   # reset local counter after sleeping


def _handle_429(resp, label: str, max_wait: float = 1200.0) -> float:
    """
    Called when we receive HTTP 429.  Reads x-rate-limit-reset to find the
    EXACT moment X will drop the rate limit, sleeps until then, and returns
    the number of seconds we slept.  Raises RateLimitError if the reset is
    unreasonably far in the future (broken token, not just a window).
    """
    now = time.time()
    reset_header = resp.headers.get("x-rate-limit-reset", "")
    try:
        reset_at = float(reset_header)
    except (ValueError, TypeError):
        reset_at = now + 900   # default: assume 15-minute window

    _rate_state["reset_at"]   = reset_at
    _rate_state["remaining"]  = 0

    wait = max(reset_at - now, 0.0) + random.uniform(5, 12)
    log.warning(
        "[%s] HTTP 429 — window resets in %.0fs (sleeping %.0fs …)",
        label, max(reset_at - now, 0.0), wait,
    )
    if wait > max_wait:
        raise RateLimitError(
            f"[{label}] Rate-limit reset is {wait:.0f}s away — "
            "token may be suspended.  Aborting."
        )
    time.sleep(wait)
    _rate_state["remaining"] = 999   # window has reset; allow requests again
    return wait


# ── Twitter constants ─────────────────────────────────────────────────────────
PUBLIC_BEARER = (
    "AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D"
    "1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"
)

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

_GQL_TARGET_OPS = {"UserTweets", "UserByScreenName", "UserTweetsAndReplies"}
_GQL_ID_PATTERN = re.compile(
    r'queryId:"([^"]{10,})",operationName:"(' + "|".join(_GQL_TARGET_OPS) + r')"'
)


# ══════════════════════════════════════════════════════════════════════════════
# Session management
# ══════════════════════════════════════════════════════════════════════════════

def _session_path(cfg) -> Path:
    p = Path(cfg.SESSION_FILE)
    if not p.is_absolute():
        # Resolve relative to the scraper directory (where auth_scraper.py lives)
        p = Path(__file__).resolve().parent / p
    return p


def _load_session(cfg) -> dict | None:
    p = _session_path(cfg)
    if not p.exists():
        return None
    try:
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def _save_session(sess: dict, cfg) -> None:
    p = _session_path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(sess, fh, indent=2)
    tmp.replace(p)
    log.info("Session saved → %s", p)


def _session_is_valid(sess: dict) -> bool:
    return bool(
        sess.get("auth_token")
        and sess.get("csrf")
        and sess.get("cookies")
    )


# ── JS-bundle query-ID discovery ──────────────────────────────────────────────

def _scan_bundles(bundle_urls: list[str], query_ids: dict) -> None:
    hdrs = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )
    }
    for url in bundle_urls:
        if all(op in query_ids for op in _GQL_TARGET_OPS):
            break
        try:
            r = requests.get(url, timeout=30, headers=hdrs)
            if r.status_code != 200:
                continue
            for qid, op in _GQL_ID_PATTERN.findall(r.text):
                if op not in query_ids:
                    query_ids[op] = qid
                    log.info("[js-bundle] %s → queryId=%s", op, qid)
        except Exception:
            pass


def _discover_query_ids(sess: dict) -> dict:
    """Scrape Twitter JS bundles to find current GraphQL query IDs."""
    found: dict[str, str] = {}
    plain_hdrs = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Cookie": f"lang=en; auth_token={sess.get('auth_token', '')}; ct0={sess.get('csrf', '')}",
    }
    for probe in ("https://x.com/BBCWorld", "https://x.com/twitter", "https://x.com"):
        try:
            r = requests.get(probe, headers=plain_hdrs, allow_redirects=True, timeout=20)
            bundle_urls = list(set(re.findall(
                r'https://abs\.twimg\.com/responsive-web/client-web/[^\s"\'>]+\.js',
                r.text,
            )))
            if bundle_urls:
                log.info("Found %d JS bundle(s) at %s — scanning …", len(bundle_urls), probe)
                _scan_bundles(bundle_urls, found)
                break
        except Exception as e:
            log.debug("Bundle probe failed for %s: %s", probe, e)
    return found


# ── Playwright login (only needed once) ───────────────────────────────────────

def _playwright_login(username: str, password: str, email: str, test_account: str) -> dict:
    """
    Open a real browser, log in, intercept session credentials and query IDs.
    Returns a session dict ready to be saved.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        log.error("Playwright not installed. Run: pip install playwright && playwright install chromium")
        raise

    sess: dict = {
        "bearer": PUBLIC_BEARER,
        "csrf": "",
        "auth_token": "",
        "cookies": {},
        "query_ids": {},
    }

    def _grab_gql(url: str) -> None:
        if "/i/api/graphql/" in url:
            parts = url.split("/i/api/graphql/")[1].split("/")
            if len(parts) >= 2:
                qid, op = parts[0], parts[1].split("?")[0]
                if op in _GQL_TARGET_OPS and op not in sess["query_ids"]:
                    sess["query_ids"][op] = qid
                    log.info("[intercept] %s → queryId=%s", op, qid)

    def _on_request(req) -> None:
        hdrs = req.headers
        auth = hdrs.get("authorization", "")
        if auth.startswith("Bearer ") and len(auth) > 50:
            sess["bearer"] = auth[len("Bearer "):]
        csrf = hdrs.get("x-csrf-token", "")
        if csrf:
            sess["csrf"] = csrf
        _grab_gql(req.url)

    def _on_response(resp) -> None:
        _grab_gql(resp.url)

    def _wait(lo=1.0, hi=2.5):
        time.sleep(random.uniform(lo, hi))

    def _click_next(page) -> None:
        for sel in (
            'button:has-text("Next")',
            'button:has-text("Log in")',
            '[data-testid="LoginForm_Login_Button"]',
            '[data-testid="ocfLoginNextButton"]',
            'div[role="button"]:has-text("Next")',
        ):
            try:
                # Use locator for better auto-waiting and retryability
                loc = page.locator(sel).first
                if loc.is_visible(timeout=1000):
                    loc.click()
                    return
            except Exception:
                pass
        
        # Fallback to pressing Enter
        page.keyboard.press("Enter")

    log.info("Launching browser for login …")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=False,
            args=["--disable-blink-features=AutomationControlled", "--no-first-run"],
        )
        ctx = browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            locale="en-US",
        )
        ctx.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
        )
        page = ctx.new_page()
        page.on("request", _on_request)
        page.on("response", _on_response)

        page.goto("https://x.com/i/flow/login", wait_until="domcontentloaded", timeout=60_000)
        _wait(2, 4)

        try:
            # X frequently changes this first input's attributes
            user_sel = 'input[autocomplete="username"], input[name="text"]'
            page.wait_for_selector(user_sel, timeout=20_000)
            page.locator(user_sel).first.type(username, delay=50)
            _wait(1.0, 2.0)
            _click_next(page)
            _wait(2.0, 3.5)
        except Exception as e:
            log.warning("Username field auto-fill issue: %s", e)

        try:
            v = page.query_selector('input[data-testid="ocfEnterTextTextInput"]')
            if v and v.is_visible():
                page.locator('input[data-testid="ocfEnterTextTextInput"]').first.type(email or username, delay=50)
                _wait(1.0, 2.0)
                _click_next(page)
                _wait(2.0, 3.5)
        except Exception:
            pass

        try:
            page.wait_for_selector('input[name="password"]', timeout=20_000)
            page.locator('input[name="password"]').first.type(password, delay=50)
            _wait(1.0, 2.0)
            _click_next(page)
        except Exception as e:
            log.warning("Password field auto-fill issue: %s", e)

        log.info("Waiting for home feed (complete 2FA/CAPTCHA in browser if shown) …")
        try:
            page.wait_for_url("**/home", timeout=90_000)
            log.info("✓ Logged in.")
        except Exception:
            log.warning("Timed-out waiting for /home (%s). Press ENTER when home is visible …", page.url)
            input()

        _wait(2, 4)

        # Visit the test account to trigger UserTweets API call
        log.info("Visiting @%s to capture GraphQL query IDs …", test_account)
        page.goto(f"https://x.com/{test_account}", wait_until="domcontentloaded", timeout=60_000)
        _wait(2, 3)
        for i in range(12):
            page.evaluate("window.scrollBy(0, 700)")
            _wait(0.6, 1.2)
            if "UserTweets" in sess["query_ids"]:
                log.info("✓ UserTweets captured after %d scroll(s).", i + 1)
                break
        else:
            log.warning("UserTweets not intercepted via network. Falling back to JS bundle scan …")
            html = page.content()
            bundle_urls = list(set(re.findall(
                r'https://abs\.twimg\.com/responsive-web/client-web/[^\s"\'>]+\.js',
                html,
            )))
            log.info("Found %d bundle(s) in rendered page — scanning …", len(bundle_urls))
            _scan_bundles(bundle_urls, sess["query_ids"])
            if "UserTweets" in sess["query_ids"]:
                log.info("✓ UserTweets query ID found via JS bundle scan.")
            else:
                log.warning("UserTweets query ID still not found. Run with --refresh-session after login.")

        all_cookies = ctx.cookies("https://x.com")
        cookie_map = {c["name"]: c["value"] for c in all_cookies}
        sess["cookies"] = cookie_map
        sess["auth_token"] = cookie_map.get("auth_token", "")
        if cookie_map.get("ct0"):
            sess["csrf"] = cookie_map["ct0"]

        browser.close()

    return sess


# ── ensure_session: public entry point ────────────────────────────────────────

def ensure_session(cfg) -> dict:
    """
    Load saved session if valid, otherwise run the Playwright login flow.
    Also auto-discovers missing query IDs from JS bundles.
    Returns a ready-to-use session dict.
    """
    sess = _load_session(cfg)

    if sess and _session_is_valid(sess):
        log.info("Auth session loaded from %s", _session_path(cfg))
    else:
        log.info("No valid session found — starting browser login …")
        sess = _playwright_login(
            username=cfg.X_USERNAME,
            password=cfg.X_PASSWORD,
            email=cfg.X_EMAIL,
            test_account=cfg.X_TEST_ACCOUNT,
        )
        if not _session_is_valid(sess):
            raise RuntimeError("Login failed — auth_token is empty after browser flow.")
        _save_session(sess, cfg)
        # Give the fresh session a moment before making API calls.
        # Hitting the API immediately after browser login triggers 429s.
        _warm_up = random.uniform(8, 15)
        log.info("Fresh login — pausing %.0fs before first API call …", _warm_up)
        time.sleep(_warm_up)

    # Auto-discover UserTweets query ID if missing
    if "UserTweets" not in sess.get("query_ids", {}):
        log.info("UserTweets query ID missing — discovering from JS bundles …")
        discovered = _discover_query_ids(sess)
        if discovered:
            sess.setdefault("query_ids", {}).update(discovered)
            _save_session(sess, cfg)

    return sess


# ══════════════════════════════════════════════════════════════════════════════
# API helpers
# ══════════════════════════════════════════════════════════════════════════════

def _headers(sess: dict) -> dict:
    cookie_str = "; ".join(f"{k}={v}" for k, v in sess["cookies"].items())
    return {
        "Authorization": f"Bearer {sess['bearer']}",
        "x-csrf-token": sess["csrf"],
        "x-twitter-auth-type": "OAuth2Session",
        "x-twitter-client-language": "en",
        "x-twitter-active-user": "yes",
        "Content-Type": "application/json",
        "Cookie": cookie_str,
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": "https://x.com/",
        "Origin": "https://x.com",
    }


def _resolve_user_id(sess: dict, screen_name: str, cfg=None) -> str | None:
    """
    Resolve a screen name to a numeric userId via UserByScreenName GraphQL.
    Respects x-rate-limit-reset: on 429 it sleeps until the window resets,
    then retries exactly once.  Raises RateLimitError only if still blocked.
    """
    label = f"UserByScreenName(@{screen_name})"
    qid = sess.get("query_ids", {}).get("UserByScreenName", "qW5u-DAuXpMEG0zaGVs28g")
    variables = {"screen_name": screen_name, "withSafetyModeUserFields": True}
    features = {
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
    url = (
        f"https://x.com/i/api/graphql/{qid}/UserByScreenName"
        f"?variables={quote(json.dumps(variables))}"
        f"&features={quote(json.dumps(features))}"
    )

    for attempt in (1, 2):   # two chances: before and after a rate-limit sleep
        _wait_if_rate_limited(label)
        try:
            resp = _request_with_proxy_fallback(url, _headers(sess), cfg, timeout=20)
        except Exception as e:
            log.error("%s request failed (all proxies + direct): %s", label, e)
            return None

        if resp.status_code == 200:
            _update_rate_state(resp)
            break

        if resp.status_code == 429:
            if attempt == 1:
                _handle_429(resp, label)   # sleeps until window resets, then continues
                continue
            # Still 429 after sleeping the full window — raise so main loop
            # can decide whether to keep going with the next account.
            raise RateLimitError(f"{label}: still HTTP 429 after waiting for reset")

        if resp.status_code >= 500:
            wait = random.uniform(10, 30)
            log.warning("%s HTTP %d — retrying in %.0fs …", label, resp.status_code, wait)
            time.sleep(wait)
            continue

        # Non-retriable client error (404, 403, …)
        log.error("%s HTTP %d: %s", label, resp.status_code, resp.text[:200])
        return None

    try:
        data = resp.json()
        result = data["data"]["user"]["result"]
        uid = result.get("id_str") or result.get("rest_id")
        log.info("Resolved @%s \u2192 userId=%s", screen_name, uid)
        return uid
    except Exception as e:
        log.error("Could not parse userId for @%s: %s", screen_name, e)
        return None


def _fetch_page(
    sess: dict,
    user_id: str,
    screen_name: str,
    cursor: str | None,
    count: int = 40,
    cfg=None,
) -> tuple[list[dict], str | None]:
    """
    Fetch one page of tweets.  Returns (raw_tweet_dicts, next_cursor).
    Each raw dict: {id, text, created_at, screen_name}.

    Rate-limit strategy:
      - Reads x-rate-limit-remaining on every 200 response; if it hits ≤2
        _wait_if_rate_limited() will sleep BEFORE the next call.
      - On 429 it reads x-rate-limit-reset and sleeps until that exact epoch
        time (+buffer), then retries once.  A second 429 raises RateLimitError.
      - 5xx: retries up to 3 times with a short fixed wait.
    """
    label = f"UserTweets(@{screen_name})"
    qid = sess.get("query_ids", {}).get("UserTweets", "V7H0Ur3kEJjE4xTo3BRndQ")
    variables: dict = {
        "userId": user_id,
        "count": count,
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

    server_err_count = 0
    rate_slept = False

    while True:
        _wait_if_rate_limited(label)
        try:
            resp = _request_with_proxy_fallback(url, _headers(sess), cfg, timeout=20)
        except Exception as e:
            log.error("%s request failed (all proxies + direct): %s", label, e)
            return [], None

        if resp.status_code == 200:
            _update_rate_state(resp)
            break

        if resp.status_code == 429:
            if rate_slept:
                # Already slept a full window and STILL getting 429 —
                # something is wrong with the token, not just a window.
                raise RateLimitError(
                    f"{label}: still HTTP 429 after waiting for reset — "
                    "token may be permanently rate-limited."
                )
            _handle_429(resp, label)
            rate_slept = True
            continue

        if resp.status_code >= 500:
            server_err_count += 1
            if server_err_count > 3:
                log.error("%s: too many 5xx errors — skipping page.", label)
                return [], None
            wait = random.uniform(10, 30)
            log.warning("%s HTTP %d — retrying in %.0fs …", label, resp.status_code, wait)
            time.sleep(wait)
            continue

        # Non-retriable client error
        log.error("%s HTTP %d: %s", label, resp.status_code, resp.text[:200])
        return [], None

    data = resp.json()
    tweets: list[dict] = []
    next_cursor: str | None = None

    try:
        user_result = data["data"]["user"]["result"]
        tl_wrapper = user_result.get("timeline_v2") or user_result.get("timeline") or {}
        timeline = tl_wrapper.get("timeline", {})
        instructions = timeline.get("instructions", [])

        for instruction in instructions:
            instr_type = instruction.get("type", "")
            if instr_type not in ("TimelineAddEntries", "") and "entries" not in instruction:
                continue
            for entry in instruction.get("entries", []):
                entry_id = entry.get("entryId", "")

                # Cursor entry
                if "cursor-bottom" in entry_id or "cursor-top" in entry_id:
                    content = entry.get("content", {})
                    if (
                        content.get("entryType") == "TimelineTimelineCursor"
                        and content.get("cursorType") == "Bottom"
                    ):
                        next_cursor = content.get("value")
                    continue

                # Tweet entry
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

                # Resolve screen_name: try core path, fall back to the queried account
                sn = (
                    tw_result.get("core", {})
                    .get("user_results", {})
                    .get("result", {})
                    .get("legacy", {})
                    .get("screen_name", "")
                ) or screen_name   # ← fallback fixes empty URL issue

                tweets.append({
                    "id": tweet_id,
                    "text": legacy.get("full_text", legacy.get("text", "")),
                    "created_at": legacy.get("created_at", ""),
                    "screen_name": sn,
                })

    except (KeyError, TypeError) as e:
        log.warning("Parsing error for @%s page: %s", screen_name, e)

    return tweets, next_cursor


# ══════════════════════════════════════════════════════════════════════════════
# Main scrape function (called by main.py)
# ══════════════════════════════════════════════════════════════════════════════

def scrape_account_api(
    sess: dict,
    account: str,
    conn,
    scraped_urls: set[str],
    cfg,
    on_batch=None,
) -> list[dict]:
    """
    Fetch all new tweets for @account using the authenticated GraphQL API.
    Returns list of formatted tweet dicts matching the existing output schema:
        {text, date, time, displayTime, tweetUrl, scraped_at}

    Respects:
        cfg.MAX_TWEETS      — stop after this many new tweets (0 = unlimited)
        cfg.SCRAPE_FROM_YEAR — skip and stop when tweet year < this (0 = unlimited)

    If *on_batch* is provided it is called with the running ``new_tweets``
    list after every API page that yields new tweets, so the caller can
    flush to disk incrementally.
    """
    user_id = _resolve_user_id(sess, account, cfg)
    if not user_id:
        log.error("Cannot resolve userId for @%s — skipping.", account)
        return []

    from_year: int = cfg.SCRAPE_FROM_YEAR
    max_tw: int = cfg.MAX_TWEETS
    max_empty: int = getattr(cfg, "MAX_EMPTY_API_PAGES", 3)
    new_tweets: list[dict] = []
    cursor: str | None = None
    prev_cursor: str | None = None
    page_num = 0
    consecutive_empty = 0
    stop = False

    while not stop:
        page_num += 1
        log.info("@%s — page %d  cursor=%s", account, page_num, cursor or "<start>")

        raw_batch, cursor = _fetch_page(sess, user_id, account, cursor, cfg=cfg)
        added = 0

        for raw in raw_batch:
            url = f"https://x.com/{raw['screen_name']}/status/{raw['id']}"

            # Year-range filter
            if from_year:
                ca = raw.get("created_at", "")
                try:
                    tweet_year = int(ca.split()[-1])   # last token of "Tue Feb 24 ... 2026"
                    if tweet_year < from_year:
                        log.info(
                            "@%s: reached year %d (limit %d) — stopping pagination.",
                            account, tweet_year, from_year,
                        )
                        stop = True
                        break
                except Exception:
                    pass

            if url in scraped_urls:
                continue

            ist = _utc_twitter_to_ist(raw["created_at"])
            tweet = {
                "text": _clean_text(raw["text"]),
                "date": ist["date"],
                "time": ist["time"],
                "displayTime": ist["display"],
                "tweetUrl": url,
                "scraped_at": _ist_now_str(),
            }
            new_tweets.append(tweet)
            scraped_urls.add(url)
            mark_url_scraped(conn, url, account)
            added += 1

            if max_tw and len(new_tweets) >= max_tw:
                log.info("@%s: hit MAX_TWEETS (%d) — stopping.", account, max_tw)
                stop = True
                break

        log.info("@%s page %d: +%d new tweets (total so far: %d)", account, page_num, added, len(new_tweets))

        # Track consecutive empty pages
        if added == 0:
            consecutive_empty += 1
        else:
            consecutive_empty = 0

        # Incremental save — flush to disk after every page with new tweets
        if added > 0 and on_batch:
            on_batch(new_tweets)

        if not cursor:
            log.info("@%s: no more cursor — end of timeline.", account)
            break

        # Stop if cursor repeats (X is stuck in a loop)
        if cursor == prev_cursor:
            log.info("@%s: cursor unchanged — stuck, stopping.", account)
            break
        prev_cursor = cursor

        # Stop after too many pages with 0 new tweets
        if consecutive_empty >= max_empty:
            log.info(
                "@%s: %d consecutive empty pages — all caught up, stopping.",
                account, consecutive_empty,
            )
            break

        if stop:
            break

        # Polite delay between pages
        time.sleep(random.uniform(1.5, 3.5))

    return new_tweets
