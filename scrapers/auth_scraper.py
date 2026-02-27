"""
scrapers/auth_scraper.py
========================
Authenticated GraphQL-based tweet fetcher (synchronous, via requests).

This module is the auth counterpart to dom_scraper.py.
It uses a saved session (sessions/session.json) to call X's internal
UserTweets GraphQL endpoint directly — no browser needed per
scrape cycle, giving access to full tweet history.

Public API used by main.py
--------------------------
    ensure_session(cfg)  → dict
    scrape_account_api(sess, account, conn, scraped_urls, cfg) → list[dict]
    RateLimitError
"""

from __future__ import annotations

import json
import os
import random
import re
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote

import requests

from config.settings import ROOT_DIR
from utils.logger import get_logger
from utils.text import clean_text, utc_twitter_to_ist, ist_now_str
from db.sqlite_store import mark_url_scraped

log = get_logger()

LOGS_DIR = ROOT_DIR / "logs"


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
    direct (no proxy) if all proxies fail.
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


class RateLimitError(Exception):
    """Raised when X's API returns 429 and the rate-limit window is too far away."""


# ── Module-level rate-limit state ─────────────────────────────────────────────
_rate_state: dict = {
    "reset_at": 0.0,
    "remaining": 999,
}


def _update_rate_state(resp) -> None:
    try:
        remaining = int(resp.headers.get("x-rate-limit-remaining", 999))
        reset_at  = float(resp.headers.get("x-rate-limit-reset", 0))
        _rate_state["remaining"] = remaining
        if reset_at:
            _rate_state["reset_at"] = reset_at
    except (ValueError, TypeError):
        pass


def _wait_if_rate_limited(label: str) -> None:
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
        _rate_state["remaining"] = 999


def _handle_429(resp, label: str, max_wait: float = 1200.0) -> float:
    now = time.time()
    reset_header = resp.headers.get("x-rate-limit-reset", "")
    try:
        reset_at = float(reset_header)
    except (ValueError, TypeError):
        reset_at = now + 900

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
    _rate_state["remaining"] = 999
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
        p = ROOT_DIR / p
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
    Open a real browser, log in with human-like behaviour, intercept session
    credentials and query IDs.  Returns a session dict ready to be saved.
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

    # ── Human-like helpers ────────────────────────────────────────────────
    def _wait(lo=1.0, hi=2.5):
        time.sleep(random.uniform(lo, hi))

    def _human_type(locator, text, delay_lo=40, delay_hi=120):
        """Type text character-by-character with random per-key delays."""
        locator.click()
        _wait(0.3, 0.6)
        for ch in text:
            locator.type(ch, delay=0)
            time.sleep(random.uniform(delay_lo / 1000, delay_hi / 1000))
        _wait(0.5, 1.0)

    def _random_mouse_moves(page, count=2):
        """Move mouse to random viewport positions like a human."""
        for _ in range(count):
            x = random.randint(100, 800)
            y = random.randint(100, 600)
            page.mouse.move(x, y)
            _wait(0.2, 0.5)

    def _click_next(page) -> None:
        for sel in (
            '[data-testid="LoginForm_Login_Button"]',
            '[data-testid="ocfLoginNextButton"]',
            'button:has-text("Next")',
            'button:has-text("Log in")',
            'div[role="button"]:has-text("Next")',
            'div[role="button"]:has-text("Log in")',
        ):
            try:
                loc = page.locator(sel).first
                if loc.is_visible(timeout=2000):
                    log.info("[login] _click_next: clicking '%s'", sel)
                    _wait(0.3, 0.8)
                    loc.click()
                    return
            except Exception:
                pass
        # Fallback: Tab to the next button and press Enter
        log.info("[login] _click_next: no button found — pressing Enter")
        page.keyboard.press("Enter")

    # ── Stealth mode ─────────────────────────────────────────────────────
    try:
        from playwright_stealth import Stealth
        _stealth = Stealth()
        _has_stealth = True
    except ImportError:
        _stealth = None
        _has_stealth = False
        log.warning("playwright-stealth not installed. Run: pip install playwright-stealth")

    log.info("Launching browser for login (stealth=%s) …", _has_stealth)
    with sync_playwright() as pw:
        # Use the real Chrome installation (much harder for Twitter to fingerprint)
        browser = pw.chromium.launch(
            headless=False,
            channel="chrome",                     # use real Chrome, not Playwright Chromium
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-infobars",
            ],
        )
        ctx = browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
            ),
            locale="en-US",
        )
        page = ctx.new_page()

        # Stealth patches are NOT needed when using real Chrome (channel="chrome")
        # and can sometimes interfere. Skip them.

        page.on("request", _on_request)
        page.on("response", _on_response)

        # ── Navigate to login page ────────────────────────────────────────
        log.info("[login] Opening X login page …")
        page.goto("https://x.com/i/flow/login", wait_until="domcontentloaded", timeout=60_000)
        _wait(3, 5)
        _random_mouse_moves(page, 3)
        log.info("[login] Page loaded — URL: %s", page.url)

        # ── Step 1: Username ──────────────────────────────────────────────
        log.info("[login] Step 1: Entering username @%s …", username)
        step1_done = False
        try:
            user_sel = 'input[autocomplete="username"], input[name="text"]'
            page.wait_for_selector(user_sel, state="visible", timeout=30_000)
            _wait(1.0, 2.0)
            _random_mouse_moves(page)
            user_input = page.locator(user_sel).first

            # Type username using real keyboard events (not fill — anti-bot detects it)
            user_input.click()
            _wait(0.5, 1.0)
            # Clear field first
            page.keyboard.press("Control+a")
            _wait(0.1, 0.2)
            page.keyboard.press("Backspace")
            _wait(0.3, 0.5)
            # Type with per-key delay (simulates real typing)
            page.keyboard.type(username, delay=random.randint(60, 130))
            _wait(0.5, 1.0)

            # Verify the value was actually set
            val = user_input.input_value()
            log.info("[login] Step 1: Typed '%s' (field value = '%s')", username, val)

            if val != username:
                log.warning("[login] Step 1: Keyboard input didn't stick — retrying …")
                user_input.click()
                _wait(0.2, 0.4)
                page.keyboard.press("Control+a")
                page.keyboard.press("Backspace")
                _wait(0.3, 0.5)
                page.keyboard.type(username, delay=random.randint(80, 150))
                val = user_input.input_value()
                log.info("[login] Step 1: After retry, value = '%s'", val)

            _wait(1.0, 2.0)

            # Submit: Try multiple methods in sequence
            # Method 1: Press Enter while input is focused (simplest, most natural)
            log.info("[login] Step 1: Pressing Enter to submit username …")
            page.keyboard.press("Enter")
            _wait(3.0, 5.0)

            # Check if it worked
            still_username_m1 = page.evaluate("""() => {
                const inp = document.querySelector('input[autocomplete="username"]');
                return inp && inp.getBoundingClientRect().width > 0;
            }""")

            if still_username_m1:
                # Method 2: Click Next button with Playwright locator.click()
                log.info("[login] Step 1: Enter didn't work — trying Playwright click on Next …")
                try:
                    page.locator('button:has-text("Next")').first.click(timeout=5000)
                    _wait(3.0, 5.0)
                except Exception:
                    pass

            still_username_m2 = page.evaluate("""() => {
                const inp = document.querySelector('input[autocomplete="username"]');
                return inp && inp.getBoundingClientRect().width > 0;
            }""")

            if still_username_m2:
                # Method 3: Mouse-click at button coordinates
                log.info("[login] Step 1: Locator click didn't work — trying mouse coordinates …")
                try:
                    btn = page.locator('button:has-text("Next")').first
                    box = btn.bounding_box()
                    if box:
                        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                        _wait(3.0, 5.0)
                except Exception:
                    pass

            # Final check: did the page transition?
            for check in range(10):
                # Check if the page has moved away from username step
                still_username = page.evaluate("""() => {
                    const inp = document.querySelector('input[autocomplete="username"]');
                    return inp && inp.getBoundingClientRect().width > 0;
                }""")
                if not still_username:
                    step1_done = True
                    log.info("[login] Step 1: Page transitioned ✓  URL: %s", page.url)
                    break
                _wait(0.8, 1.2)
            else:
                log.warning("[login] Step 1: Page did NOT transition after clicking Next.")
                # Dump page state + any visible error text
                try:
                    errors = page.evaluate("""() => {
                        const texts = [];
                        document.querySelectorAll('span, div[role="alert"], [data-testid]').forEach(el => {
                            const t = (el.textContent || '').trim();
                            const rect = el.getBoundingClientRect();
                            if (t && t.length > 3 && t.length < 200 && rect.width > 0 && rect.height > 0) {
                                texts.push(t);
                            }
                        });
                        return [...new Set(texts)];
                    }""")
                    log.info("[login] Visible text on page: %s", errors[:15])
                except Exception:
                    pass
                # Take screenshot for debugging
                try:
                    ss = os.path.join(str(ROOT_DIR), "logs", f"step1_stuck_{username}.png")
                    page.screenshot(path=ss, full_page=True)
                    log.info("[login] Step 1: Screenshot → %s", ss)
                except Exception:
                    pass

        except Exception as e:
            log.error("[login] Step 1 FAILED (username field): %s", e)

        if not step1_done:
            log.info(
                "[login] >>> Username step didn't advance automatically.\n"
                "        >>> Please type username, click Next manually.\n"
                "        >>> Press ENTER here when you see the next screen …"
            )
            input()

        # ── Step 2 + 3:  Detect what Twitter shows next  ─────────────────
        #
        # After entering the username, Twitter may show ONE of these:
        #   A) Password field directly
        #   B) Email / phone verification challenge
        #   C) CAPTCHA or unknown challenge
        #
        # We poll for up to 45 seconds, detecting each state.
        # ──────────────────────────────────────────────────────────────────

        PW_SEL        = 'input[name="password"]'
        VERIFY_SEL    = 'input[data-testid="ocfEnterTextTextInput"]'
        # Some alt selectors Twitter uses for verification
        VERIFY_ALT    = 'input[name="text"]'

        password_done  = False

        # helper: dump all visible inputs + buttons on debug ticks
        def _dump_page_state(tick: int):
            """Log all visible inputs / buttons for debugging."""
            try:
                info = page.evaluate("""() => {
                    const results = [];
                    document.querySelectorAll('input, button, [role="button"]').forEach(el => {
                        const rect = el.getBoundingClientRect();
                        if (rect.width > 0 && rect.height > 0) {
                            results.push({
                                tag: el.tagName,
                                type: el.type || '',
                                name: el.name || '',
                                placeholder: el.placeholder || '',
                                text: (el.textContent || '').trim().slice(0, 40),
                                testid: el.getAttribute('data-testid') || '',
                                autocomplete: el.autocomplete || '',
                            });
                        }
                    });
                    return results;
                }""")
                log.info("[login] Page state at tick %d:", tick)
                for el in info:
                    log.info("  %s | type=%s name=%s placeholder='%s' text='%s' testid=%s autocomplete=%s",
                             el["tag"], el["type"], el["name"],
                             el["placeholder"], el["text"], el["testid"], el["autocomplete"])
            except Exception as e:
                log.debug("[login] _dump_page_state error: %s", e)

        for attempt in range(45):       # poll every 1 s, up to 45 s
            # Dump full page state on ticks 0, 5, 15, 30 for diagnostics
            if attempt in (0, 5, 15, 30):
                _dump_page_state(attempt)

            log.debug("[login] detect-loop tick %d — URL: %s", attempt, page.url)

            # ── Check: already on /home? (maybe auto-logged-in) ───────────
            if "/home" in page.url:
                log.info("[login] ✓ Already on home feed — login complete!")
                password_done = True
                break

            # ── Check A: password field visible? ──────────────────────────
            pw_el = page.query_selector(PW_SEL)
            if pw_el:
                try:
                    if pw_el.is_visible():
                        log.info("[login] Step 3: Password field found — entering password …")
                        _wait(1.0, 2.0)
                        _random_mouse_moves(page)
                        pw_input = page.locator(PW_SEL).first
                        pw_input.click()
                        _wait(0.3, 0.5)
                        pw_input.fill(password)
                        _wait(1.0, 2.0)
                        # Click Log in button via JS
                        page.evaluate("""() => {
                            const btns = Array.from(document.querySelectorAll('button, div[role="button"]'));
                            const btn = btns.find(b => /Log in|Log In|Submit|Next/i.test(b.textContent.trim()));
                            if (btn) btn.click();
                        }""")
                        _wait(3.0, 5.0)
                        log.info("[login] Step 3: Password entered ✓  URL: %s", page.url)
                        password_done = True
                        break
                except Exception:
                    pass

            # ── Check B: email / phone verification field? ────────────────
            verify_el = page.query_selector(VERIFY_SEL)
            if verify_el:
                try:
                    if verify_el.is_visible():
                        log.info("[login] Step 2: Email/phone verification requested!")
                        _wait(1.0, 2.0)
                        _random_mouse_moves(page)
                        verify_input = page.locator(VERIFY_SEL).first
                        verify_input.click()
                        _wait(0.3, 0.5)
                        verify_input.fill(email or username)
                        _wait(1.0, 2.0)
                        page.evaluate("""() => {
                            const btns = Array.from(document.querySelectorAll('button, div[role="button"]'));
                            const btn = btns.find(b => /Next|Submit|Continue/i.test(b.textContent.trim()));
                            if (btn) btn.click();
                        }""")
                        _wait(3.0, 5.0)
                        log.info("[login] Step 2: Verification submitted ✓  URL: %s", page.url)
                        # Don't break — continue looping to find the password field next
                        continue
                except Exception:
                    pass

            # ── Check B-alt: generic input[name="text"] that is NOT the
            #    username field (different page) ───────────────────────────
            #    After username step succeeded, any text input is likely
            #    a verification challenge.
            alt_el = page.query_selector(VERIFY_ALT)
            if alt_el:
                try:
                    if alt_el.is_visible():
                        # Verify this is NOT the username step (username step has autocomplete=username)
                        ac = alt_el.get_attribute("autocomplete") or ""
                        if ac != "username":
                            placeholder = alt_el.get_attribute("placeholder") or ""
                            log.info("[login] Step 2 (alt): Text input detected — autocomplete='%s' placeholder='%s'", ac, placeholder)
                            _wait(1.0, 2.0)
                            _random_mouse_moves(page)
                            alt_input = page.locator(VERIFY_ALT).first
                            alt_input.click()
                            _wait(0.3, 0.5)
                            alt_input.fill(email or username)
                            _wait(1.0, 2.0)
                            page.evaluate("""() => {
                                const btns = Array.from(document.querySelectorAll('button, div[role="button"]'));
                                const btn = btns.find(b => /Next|Submit|Continue/i.test(b.textContent.trim()));
                                if (btn) btn.click();
                            }""")
                            _wait(3.0, 5.0)
                            log.info("[login] Step 2 (alt): Verification submitted ✓  URL: %s", page.url)
                            continue
                except Exception:
                    pass

            _wait(0.8, 1.2)     # sleep before next poll

        if not password_done:
            log.warning(
                "[login] Could not auto-detect password field after 45 s.  URL: %s", page.url,
            )
            # Save a screenshot for debugging
            try:
                ss_path = os.path.join(str(ROOT_DIR), "logs", f"login_stuck_{username}.png")
                page.screenshot(path=ss_path, full_page=True)
                log.info("[login] Screenshot saved → %s", ss_path)
            except Exception:
                pass
            log.info(
                "[login] >>> Complete the login manually in the browser.\n"
                "        >>> Enter password, solve any CAPTCHA / 2FA.\n"
                "        >>> Press ENTER here when you see the home feed …"
            )
            input()

        # ── Step 4: Wait for home feed ────────────────────────────────────
        if "/home" not in page.url:
            log.info("[login] Waiting for home feed (URL: %s) …", page.url)
            try:
                page.wait_for_url("**/home", timeout=120_000)
                log.info("[login] ✓ Logged in — reached home feed!")
            except Exception:
                log.warning(
                    "[login] Timed-out waiting for /home  (URL: %s).\n"
                    "        Complete any 2FA or CAPTCHA in the browser.\n"
                    "        Press ENTER here when you see the home feed …",
                    page.url,
                )
                input()
        else:
            log.info("[login] ✓ Already on home feed.")

        _wait(2, 4)
        _random_mouse_moves(page, 3)

        # ── Step 5: Capture query IDs ─────────────────────────────────────
        log.info("[login] Visiting @%s to capture GraphQL query IDs …", test_account)
        page.goto(f"https://x.com/{test_account}", wait_until="domcontentloaded", timeout=60_000)
        _wait(3, 5)
        for i in range(12):
            page.evaluate("window.scrollBy(0, 700)")
            _wait(0.8, 1.5)
            if "UserTweets" in sess["query_ids"]:
                log.info("[login] ✓ UserTweets captured after %d scroll(s).", i + 1)
                break
        else:
            log.warning("[login] UserTweets not intercepted via network. Falling back to JS bundle scan …")
            page_html = page.content()
            bundle_urls = list(set(re.findall(
                r'https://abs\.twimg\.com/responsive-web/client-web/[^\s"\'>]+\.js',
                page_html,
            )))
            log.info("[login] Found %d bundle(s) in rendered page — scanning …", len(bundle_urls))
            _scan_bundles(bundle_urls, sess["query_ids"])
            if "UserTweets" in sess["query_ids"]:
                log.info("[login] ✓ UserTweets query ID found via JS bundle scan.")
            else:
                log.warning("[login] UserTweets query ID still not found. Run with --refresh-session after login.")

        # ── Step 6: Extract cookies ───────────────────────────────────────
        # Navigate to x.com/home to make sure all auth cookies are set
        log.info("[login] Refreshing home page to finalize cookies …")
        try:
            page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=30_000)
            _wait(3, 5)
        except Exception:
            pass

        all_cookies = ctx.cookies("https://x.com")
        cookie_map = {c["name"]: c["value"] for c in all_cookies}
        sess["cookies"] = cookie_map
        sess["auth_token"] = cookie_map.get("auth_token", "")
        if cookie_map.get("ct0"):
            sess["csrf"] = cookie_map["ct0"]

        log.info("[login] Cookies captured: %d total, auth_token=%s, csrf=%s",
                 len(cookie_map),
                 "present" if sess["auth_token"] else "MISSING",
                 "present" if sess["csrf"] else "MISSING")

        # If auth_token is still missing, the login likely didn't complete
        if not sess["auth_token"]:
            log.warning(
                "[login] auth_token MISSING — login probably did not complete.\n"
                "        Cookie names found: %s\n"
                "        If the browser shows the home feed, press ENTER to re-capture …",
                ", ".join(sorted(cookie_map.keys())) or "(none)",
            )
            input()
            # Re-capture after user confirms
            all_cookies = ctx.cookies("https://x.com")
            cookie_map = {c["name"]: c["value"] for c in all_cookies}
            sess["cookies"] = cookie_map
            sess["auth_token"] = cookie_map.get("auth_token", "")
            if cookie_map.get("ct0"):
                sess["csrf"] = cookie_map["ct0"]
            log.info("[login] Re-captured: auth_token=%s",
                     "present" if sess["auth_token"] else "STILL MISSING")

        browser.close()

    return sess


# ── ensure_session: public entry point ────────────────────────────────────────

def ensure_session(cfg) -> dict:
    """
    Load saved session if valid, otherwise run the Playwright login flow.
    Also auto-discovers missing query IDs from JS bundles.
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
        _warm_up = random.uniform(8, 15)
        log.info("Fresh login — pausing %.0fs before first API call …", _warm_up)
        time.sleep(_warm_up)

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

    for attempt in (1, 2):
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
                _handle_429(resp, label)
                continue
            raise RateLimitError(f"{label}: still HTTP 429 after waiting for reset")

        if resp.status_code >= 500:
            wait = random.uniform(10, 30)
            log.warning("%s HTTP %d — retrying in %.0fs …", label, resp.status_code, wait)
            time.sleep(wait)
            continue

        log.error("%s HTTP %d: %s", label, resp.status_code, resp.text[:200])
        return None

    try:
        data = resp.json()
        result = data["data"]["user"]["result"]
        uid = result.get("id_str") or result.get("rest_id")
        log.info("Resolved @%s → userId=%s", screen_name, uid)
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

                if "cursor-bottom" in entry_id or "cursor-top" in entry_id:
                    content = entry.get("content", {})
                    if (
                        content.get("entryType") == "TimelineTimelineCursor"
                        and content.get("cursorType") == "Bottom"
                    ):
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
    Returns list of formatted tweet dicts.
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

            if from_year:
                ca = raw.get("created_at", "")
                try:
                    tweet_year = int(ca.split()[-1])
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

            ist = utc_twitter_to_ist(raw["created_at"])
            tweet = {
                "text": clean_text(raw["text"]),
                "date": ist["date"],
                "time": ist["time"],
                "displayTime": ist["display"],
                "tweetUrl": url,
                "scraped_at": ist_now_str(),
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

        if added == 0:
            consecutive_empty += 1
        else:
            consecutive_empty = 0

        if added > 0 and on_batch:
            on_batch(new_tweets)

        if not cursor:
            log.info("@%s: no more cursor — end of timeline.", account)
            break

        if cursor == prev_cursor:
            log.info("@%s: cursor unchanged — stuck, stopping.", account)
            break
        prev_cursor = cursor

        if consecutive_empty >= max_empty:
            log.info(
                "@%s: %d consecutive empty pages — all caught up, stopping.",
                account, consecutive_empty,
            )
            break

        if stop:
            break

        time.sleep(random.uniform(1.5, 3.5))

    return new_tweets
