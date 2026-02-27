"""
X (Twitter) Scraper — all Playwright-based scraping logic.

This module owns:
  - Browser / context creation (with optional proxy)
  - Human-like behaviour helpers (delays, jitter, hover, etc.)
  - DOM extraction of tweets
  - Block / rate-limit detection
  - Scrolling & collecting tweets for a single account
"""

from __future__ import annotations

import html
import random
import re
import sqlite3
import time
from datetime import datetime, timezone, timedelta

from logger import get_logger, log_block
from dedup import mark_url_scraped

log = get_logger()

# IST offset (UTC+5:30)
IST = timezone(timedelta(hours=5, minutes=30))


# ──────────────────────────────────────────────────────────────────────────────
# Text cleaning
# ──────────────────────────────────────────────────────────────────────────────

def _clean_text(text: str) -> str:
    """
    Normalize tweet text:
    - Decode residual HTML entities (e.g. &amp; → &, &lt; → <)
    - Strip invisible Unicode bidirectional/format control characters
      (Twitter embeds U+2068/U+2069 around names which garble the text)
    - Normalize line endings and collapse excess blank lines
    - Strip leading/trailing whitespace
    """
    if not text:
        return text
    # Decode any residual HTML entities
    text = html.unescape(text)
    # Remove Unicode directional/format control characters
    # Targets: zero-width spaces, LTR/RTL marks, bidi isolates, etc.
    text = re.sub(r'[\u200b-\u200d\u200e\u200f\u202a-\u202f\u2060-\u206f\ufeff]', '', text)
    # Normalize line endings
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    # Collapse 3+ consecutive newlines to at most two
    text = re.sub(r'\n{3,}', '\n\n', text)
    # Collapse multiple spaces/tabs on the same line to one space
    text = re.sub(r'[ \t]{2,}', ' ', text)
    return text.strip()


# ──────────────────────────────────────────────────────────────────────────────
# Time helpers
# ──────────────────────────────────────────────────────────────────────────────

def _now_ist() -> datetime:
    return datetime.now(IST)


def _utc_to_ist(utc_str: str) -> dict:
    """
    Convert a UTC ISO-8601 timestamp to IST date & time strings.
    Returns ``{"date": "24-Feb-2026", "time": "10:24:35 AM IST"}``.
    """
    if not utc_str:
        return {"date": "", "time": ""}
    try:
        dt = datetime.fromisoformat(utc_str.replace("Z", "+00:00")).astimezone(IST)
        return {
            "date": dt.strftime("%d-%b-%Y"),
            "time": dt.strftime("%I:%M:%S %p IST"),
        }
    except Exception:
        return {"date": "", "time": ""}


def _ist_now_str() -> str:
    """Return current IST as ``'24-Feb-2026 10:24:35 AM IST'``."""
    return _now_ist().strftime("%d-%b-%Y %I:%M:%S %p IST")


# ──────────────────────────────────────────────────────────────────────────────
# Human-like behaviour helpers
# ──────────────────────────────────────────────────────────────────────────────

def human_delay(cfg) -> None:
    if not cfg.HUMAN_MODE:
        return
    time.sleep(random.uniform(cfg.HUMAN_DELAY_MIN, cfg.HUMAN_DELAY_MAX))


def human_mouse_jitter(page, cfg) -> None:
    if not cfg.HUMAN_MODE or random.random() > cfg.MOUSE_MOVE_CHANCE:
        return
    try:
        tx = random.randint(100, cfg.VIEWPORT_WIDTH - 100)
        ty = random.randint(100, cfg.VIEWPORT_HEIGHT - 100)
        page.mouse.move(tx, ty, steps=random.randint(2, 4))
    except Exception:
        pass


def human_read_pause(cfg) -> None:
    if not cfg.HUMAN_MODE or random.random() > cfg.READ_PAUSE_CHANCE:
        return
    time.sleep(random.uniform(cfg.READ_PAUSE_MIN, cfg.READ_PAUSE_MAX))


def human_scroll_up(page, cfg) -> None:
    if not cfg.HUMAN_MODE or random.random() > cfg.SCROLL_UP_CHANCE:
        return
    pixels = random.randint(100, 400)
    page.evaluate(f"window.scrollBy(0, -{pixels})")
    time.sleep(random.uniform(0.5, 1.5))


def human_hover_tweet(page, cfg) -> None:
    if not cfg.HUMAN_MODE or random.random() > cfg.HOVER_CHANCE:
        return
    try:
        articles = page.query_selector_all('article[data-testid="tweet"]')
        if not articles:
            return
        target = random.choice(articles)
        box = target.bounding_box()
        if not box:
            return
        x = box["x"] + random.uniform(box["width"] * 0.2, box["width"] * 0.8)
        y = box["y"] + random.uniform(box["height"] * 0.2, box["height"] * 0.8)
        page.mouse.move(x, y, steps=random.randint(2, 5))
        time.sleep(random.uniform(cfg.HOVER_DURATION_MIN, cfg.HOVER_DURATION_MAX))
    except Exception:
        pass


def human_distraction_pause(cfg) -> None:
    if not cfg.HUMAN_MODE or random.random() > cfg.DISTRACTION_CHANCE:
        return
    pause = random.uniform(cfg.DISTRACTION_PAUSE_MIN, cfg.DISTRACTION_PAUSE_MAX)
    log.debug("Distraction pause: %.1fs", pause)
    time.sleep(pause)


def human_scroll_distance() -> int:
    base = random.randint(600, 1200)
    r = random.random()
    if r < 0.10:
        base = random.randint(300, 500)
    elif r < 0.15:
        base = random.randint(1400, 2000)
    return base


# ──────────────────────────────────────────────────────────────────────────────
# Page interaction helpers
# ──────────────────────────────────────────────────────────────────────────────

def extract_tweets_from_page(page) -> list[dict]:
    """Pull tweet data from the currently rendered DOM."""
    return page.evaluate(r"""() => {
        // Walk a tweetText node and collect visible text + emoji alt chars
        function getTweetText(root) {
            if (!root) return '';
            let out = '';
            const walk = (node) => {
                if (node.nodeType === 3) {          // TEXT_NODE
                    out += node.nodeValue;
                } else if (node.nodeType === 1) {   // ELEMENT_NODE
                    if (node.tagName === 'IMG') {
                        // Twitter renders emoji as <img alt="🔥">
                        out += node.getAttribute('alt') || '';
                    } else {
                        for (const child of node.childNodes) walk(child);
                    }
                }
            };
            for (const child of root.childNodes) walk(child);
            return out.trim();
        }

        const articles = document.querySelectorAll('article[data-testid="tweet"]');
        const results = [];
        for (const article of articles) {
            try {
                const textEl = article.querySelector('[data-testid="tweetText"]');
                const text = getTweetText(textEl);

                const timeEl = article.querySelector('time');
                const timestamp = timeEl ? timeEl.getAttribute('datetime') : '';
                const displayTime = timeEl ? timeEl.innerText.trim() : '';

                const links = article.querySelectorAll('a[href*="/"]');

                let tweetUrl = '';
                for (const a of links) {
                    const href = a.getAttribute('href') || '';
                    if (/^\/[A-Za-z0-9_]+\/status\/\d+/.test(href)) {
                        tweetUrl = 'https://x.com' + href;
                        break;
                    }
                }

                if (text || tweetUrl) {
                    results.push({ text, timestamp, displayTime, tweetUrl });
                }
            } catch(e) {}
        }
        return results;
    }""")


def wait_for_tweets_or_empty(page, cfg) -> None:
    timeout_ms = cfg.DEFAULT_TIMEOUT * 1000
    try:
        page.wait_for_selector(
            'article[data-testid="tweet"], '
            '[data-testid="emptyState"], '
            '[data-testid="empty_state_header_text"]',
            timeout=timeout_ms,
        )
    except Exception:
        log.warning("Timed out waiting for tweets to appear.")


def dismiss_popups(page, cfg) -> None:
    for sel in (
        '[data-testid="xMigrationBottomBar"] button',
        '[role="dialog"] [data-testid="app-bar-close"]',
        'div[role="dialog"] button[aria-label="Close"]',
        '[data-testid="sheetDialog"] button',
    ):
        try:
            btn = page.query_selector(sel)
            if btn and btn.is_visible():
                btn.click()
                human_delay(cfg)
        except Exception:
            pass


def handle_login_wall(page, cfg) -> None:
    try:
        overlay = page.query_selector(
            '[data-testid="loginButton"], [data-testid="signupButton"]'
        )
        if overlay:
            log.warning("Login wall detected — dismissing.")
            page.keyboard.press("Escape")
            time.sleep(random.uniform(0.8, 1.5))
            dismiss_popups(page, cfg)
    except Exception:
        pass


def detect_block(page, account: str, root_dir) -> bool:
    """
    Detect whether X/Twitter has blocked / rate-limited us.
    Logs to blocked.log (creates the file lazily) and returns True if blocked.
    """
    try:
        error_el = page.query_selector(
            '[data-testid="error-detail"], [data-testid="emptyState"]'
        )
        if error_el and error_el.is_visible():
            text = error_el.inner_text().strip()
            lower = text.lower()
            if any(kw in lower for kw in (
                "something went wrong",
                "try again",
                "rate limit",
                "suspended",
                "doesn't exist",
                "account suspended",
                "temporarily restricted",
            )):
                log_block(root_dir, account, text[:200])
                return True

        body_text = page.evaluate("() => document.body?.innerText?.trim() || ''")
        if not body_text:
            log_block(root_dir, account, "Blank page / no content returned")
            return True

        lower_body = body_text.lower()
        if "over capacity" in lower_body or "rate limit" in lower_body:
            log_block(root_dir, account, body_text[:200])
            return True

    except Exception as exc:
        log.debug("Block detection error: %s", exc)

    return False


# ──────────────────────────────────────────────────────────────────────────────
# Browser context factory
# ──────────────────────────────────────────────────────────────────────────────

def pick_proxy(cfg) -> dict | None:
    if not cfg.PROXY_ENABLED or not cfg.PROXIES:
        return None
    proxy_url = random.choice(cfg.PROXIES)
    log.info("Using proxy: %s", proxy_url)
    return {"server": proxy_url}


def create_browser_context(pw, cfg):
    """Launch Chromium + context with stealth and optional proxy."""
    proxy = pick_proxy(cfg)

    launch_kwargs: dict = {
        "headless": cfg.HEADLESS,
        "args": [
            "--disable-blink-features=AutomationControlled",
            "--disable-infobars",
            "--no-first-run",
            "--no-default-browser-check",
        ],
    }
    if proxy:
        launch_kwargs["proxy"] = proxy

    browser = pw.chromium.launch(**launch_kwargs)

    ctx_kwargs: dict = {
        "viewport": {"width": cfg.VIEWPORT_WIDTH, "height": cfg.VIEWPORT_HEIGHT},
        "user_agent": cfg.USER_AGENT,
        "locale": cfg.BROWSER_LOCALE,
        "timezone_id": cfg.BROWSER_TIMEZONE,
        "java_script_enabled": True,
    }
    if proxy:
        ctx_kwargs["proxy"] = proxy

    context = browser.new_context(**ctx_kwargs)

    context.add_init_script("""
        Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
        window.chrome = { runtime: {} };
        const originalQuery = window.navigator.permissions.query;
        window.navigator.permissions.query = (parameters) =>
            parameters.name === 'notifications'
                ? Promise.resolve({ state: Notification.permission })
                : originalQuery(parameters);
    """)

    page = context.new_page()
    page.set_default_timeout(cfg.DEFAULT_TIMEOUT * 1000)
    return browser, context, page


# ──────────────────────────────────────────────────────────────────────────────
# Core scraping
# ──────────────────────────────────────────────────────────────────────────────

def _format_tweet(raw: dict) -> dict:
    """
    Transform a raw DOM-extracted tweet dict into the final JSON shape
    with IST date / time fields.
    """
    ist = _utc_to_ist(raw.get("timestamp", ""))
    return {
        "text": _clean_text(raw.get("text", "")),
        "date": ist["date"],
        "time": ist["time"],
        "displayTime": raw.get("displayTime", ""),
        "tweetUrl": raw.get("tweetUrl", ""),
        "scraped_at": _ist_now_str(),
    }


def scrape_account(
    page,
    account: str,
    conn: sqlite3.Connection,
    scraped_urls: set[str],
    cfg,
    on_batch=None,
) -> list[dict]:
    """
    Scroll the profile timeline and collect new tweets.
    Skips any tweet whose URL is already in the SQLite dedup table.
    Returns a list of formatted tweet dicts.

    If *on_batch* is provided it is called with the running ``new_tweets``
    list after every scroll that yields new tweets, so the caller can
    flush to disk incrementally.
    """
    new_tweets: list[dict] = []
    consecutive_empty = 0
    scroll_count = 0
    max_tw = cfg.MAX_TWEETS

    while True:
        raw_list = extract_tweets_from_page(page)
        added = 0

        for raw in raw_list:
            url = raw.get("tweetUrl", "")
            if not url or url in scraped_urls:
                continue

            tweet = _format_tweet(raw)
            new_tweets.append(tweet)
            scraped_urls.add(url)
            mark_url_scraped(conn, url, account)
            added += 1

            if max_tw and len(new_tweets) >= max_tw:
                log.info("Hit MAX_TWEETS (%d) — stopping.", max_tw)
                if on_batch:
                    on_batch(new_tweets)
                return new_tweets

        if added == 0:
            consecutive_empty += 1
        else:
            consecutive_empty = 0
            log.info(
                "Scroll #%d: +%d tweets (total new: %d)",
                scroll_count, added, len(new_tweets),
            )
            # Incremental save — flush to disk after every scroll with new tweets
            if on_batch:
                on_batch(new_tweets)

        if consecutive_empty >= cfg.MAX_CONSECUTIVE_EMPTY:
            log.info(
                "No new tweets in %d scrolls — end of timeline.",
                cfg.MAX_CONSECUTIVE_EMPTY,
            )
            break

        # Human-like actions
        human_read_pause(cfg)
        human_mouse_jitter(page, cfg)
        human_hover_tweet(page, cfg)
        human_distraction_pause(cfg)
        human_scroll_up(page, cfg)

        if scroll_count % 5 == 0:
            dismiss_popups(page, cfg)
            handle_login_wall(page, cfg)

        dist = human_scroll_distance()
        page.evaluate(f"window.scrollBy(0, {dist})")
        scroll_count += 1

        pause = random.uniform(cfg.SCROLL_PAUSE_MIN, cfg.SCROLL_PAUSE_MAX)
        pause += consecutive_empty * random.uniform(0.3, 0.7)
        page.wait_for_timeout(int(pause * 1000))
        human_delay(cfg)

        # Mid-scroll error check
        try:
            error_el = page.query_selector(
                '[data-testid="error-detail"], [data-testid="emptyState"]'
            )
            if error_el and error_el.is_visible():
                txt = error_el.inner_text()
                if "doesn't exist" in txt.lower() or "suspended" in txt.lower():
                    log.error("Profile error for @%s: %s", account, txt.strip()[:120])
                    break
        except Exception:
            pass

    return new_tweets


def navigate_to_profile(page, account: str, cfg) -> bool:
    """Navigate to the account's profile. Returns False on failure."""
    url = f"https://x.com/{account}"
    log.info("Navigating → %s", url)
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=cfg.PAGE_LOAD_TIMEOUT * 1000)
        time.sleep(random.uniform(2.0, 4.0))
        human_mouse_jitter(page, cfg)
        dismiss_popups(page, cfg)
        handle_login_wall(page, cfg)
        wait_for_tweets_or_empty(page, cfg)
        return True
    except Exception as exc:
        log.error("Failed to load @%s: %s", account, exc)
        from pathlib import Path
        log_block(Path(__file__).resolve().parent, account, f"Navigation failed: {exc}")
        return False
