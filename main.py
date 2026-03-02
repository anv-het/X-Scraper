#!/usr/bin/env python3
"""
X (Twitter) Profile Scraper — Entry Point
==========================================

Usage:
    python main.py                          Scrape ALL accounts from accounts.csv once
    python main.py --account_name BBCWorld  Scrape a single account once
    Set CONTINUOUS=true in .env to keep polling on a loop.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import signal
import sys
import time
import random
from datetime import datetime, timezone, timedelta
from pathlib import Path

# ──────────────────────────────────────────────────────────────────────────────
# .env loader (zero external dependencies)
# ──────────────────────────────────────────────────────────────────────────────

def load_dotenv(path: str = ".env") -> None:
    env_path = Path(path)
    if not env_path.exists():
        return
    with open(env_path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            os.environ.setdefault(key, value)


# Always load .env from the same directory as this script, regardless of CWD
load_dotenv(str(Path(__file__).parent / ".env"))

# ──────────────────────────────────────────────────────────────────────────────
# Env helpers
# ──────────────────────────────────────────────────────────────────────────────

def env(key: str, default: str = "") -> str:
    return os.environ.get(key, default)

def env_bool(key: str, default: bool = False) -> bool:
    val = env(key, "").lower()
    if val in ("true", "1", "yes"):
        return True
    if val in ("false", "0", "no"):
        return False
    return default

def env_int(key: str, default: int = 0) -> int:
    try:
        return int(env(key, str(default)))
    except ValueError:
        return default

def env_float(key: str, default: float = 0.0) -> float:
    try:
        return float(env(key, str(default)))
    except ValueError:
        return default

# ──────────────────────────────────────────────────────────────────────────────
# Config
# ──────────────────────────────────────────────────────────────────────────────

class Config:
    OUTPUT_DIR: str          = env("OUTPUT_DIR", "Output")

    HEADLESS: bool           = env_bool("HEADLESS", True)
    VIEWPORT_WIDTH: int      = env_int("VIEWPORT_WIDTH", 1920)
    VIEWPORT_HEIGHT: int     = env_int("VIEWPORT_HEIGHT", 1080)
    USER_AGENT: str          = env(
        "USER_AGENT",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36",
    )
    BROWSER_LOCALE: str      = env("BROWSER_LOCALE", "en-US")
    BROWSER_TIMEZONE: str    = env("BROWSER_TIMEZONE", "America/New_York")

    CONTINUOUS: bool         = env_bool("CONTINUOUS", False)
    POLL_INTERVAL: int       = env_int("POLL_INTERVAL", 60)

    # Delay between accounts when scraping all accounts in CSV (auth API mode)
    ACCOUNT_DELAY_MIN: float = env_float("ACCOUNT_DELAY_MIN", 8.0)
    ACCOUNT_DELAY_MAX: float = env_float("ACCOUNT_DELAY_MAX", 20.0)
    # How long (seconds) to pause the whole run when X returns persistent 429
    RATE_LIMIT_COOLDOWN: int = env_int("RATE_LIMIT_COOLDOWN", 300)

    SCROLL_PAUSE_MIN: float  = env_float("SCROLL_PAUSE_MIN", 1.5)
    SCROLL_PAUSE_MAX: float  = env_float("SCROLL_PAUSE_MAX", 4.0)
    MAX_CONSECUTIVE_EMPTY: int = env_int("MAX_CONSECUTIVE_EMPTY", 15)
    # Auth API: stop pagination after this many consecutive pages with 0 new tweets
    MAX_EMPTY_API_PAGES: int = env_int("MAX_EMPTY_API_PAGES", 3)

    HUMAN_MODE: bool         = env_bool("HUMAN_MODE", True)
    HUMAN_DELAY_MIN: float   = env_float("HUMAN_DELAY_MIN", 0.3)
    HUMAN_DELAY_MAX: float   = env_float("HUMAN_DELAY_MAX", 1.8)
    MOUSE_MOVE_CHANCE: float = env_float("MOUSE_MOVE_CHANCE", 0.4)
    READ_PAUSE_CHANCE: float = env_float("READ_PAUSE_CHANCE", 0.2)
    READ_PAUSE_MIN: float    = env_float("READ_PAUSE_MIN", 1.0)
    READ_PAUSE_MAX: float    = env_float("READ_PAUSE_MAX", 5.0)
    SCROLL_UP_CHANCE: float  = env_float("SCROLL_UP_CHANCE", 0.08)
    HOVER_CHANCE: float      = env_float("HOVER_CHANCE", 0.15)
    HOVER_DURATION_MIN: float = env_float("HOVER_DURATION_MIN", 0.5)
    HOVER_DURATION_MAX: float = env_float("HOVER_DURATION_MAX", 2.0)
    DISTRACTION_CHANCE: float = env_float("DISTRACTION_CHANCE", 0.03)
    DISTRACTION_PAUSE_MIN: float = env_float("DISTRACTION_PAUSE_MIN", 5.0)
    DISTRACTION_PAUSE_MAX: float = env_float("DISTRACTION_PAUSE_MAX", 15.0)

    MAX_TWEETS: int          = env_int("MAX_TWEETS", 0)
    PAGE_LOAD_TIMEOUT: int   = env_int("PAGE_LOAD_TIMEOUT", 60)
    DEFAULT_TIMEOUT: int     = env_int("DEFAULT_TIMEOUT", 30)

    PROXY_ENABLED: bool      = env_bool("PROXY_ENABLED", False)
    PROXIES: list[str]       = [
        p.strip() for p in env("PROXIES", "").split(",") if p.strip()
    ]

    LOG_LEVEL: str           = env("LOG_LEVEL", "INFO")

    # ── Authenticated API mode ─────────────────────────────────────────────
    # Set USE_AUTH_API=true to use login credentials for full tweet history.
    # When false the existing guest/DOM scraping is used (original behaviour).
    USE_AUTH_API: bool       = env_bool("USE_AUTH_API", False)
    X_USERNAME: str          = env("X_USERNAME", "")
    X_PASSWORD: str          = env("X_PASSWORD", "")
    X_EMAIL: str             = env("X_EMAIL", "")
    X_TEST_ACCOUNT: str      = env("X_TEST_ACCOUNT", "BBCWorld")
    SESSION_FILE: str        = env("SESSION_FILE", "session.json")
    # Only keep tweets from this year onwards (0 = fetch all available history)
    SCRAPE_FROM_YEAR: int    = env_int("SCRAPE_FROM_YEAR", 0)

    # Output toggles
    SAVE_JSON: bool          = env_bool("SAVE_JSON", True)
    SAVE_CSV: bool           = env_bool("SAVE_CSV", True)

CFG = Config()
ROOT_DIR = Path(__file__).resolve().parent
ACCOUNTS_CSV = ROOT_DIR / "accounts.csv"
DB_PATH = ROOT_DIR / "scraper.db"

# IST offset
IST = timezone(timedelta(hours=5, minutes=30))

# ──────────────────────────────────────────────────────────────────────────────
# Logger init (must happen before other local imports that call get_logger)
# ──────────────────────────────────────────────────────────────────────────────
from logger import setup_logging, get_logger       # noqa: E402
setup_logging(CFG.LOG_LEVEL, ROOT_DIR)
log = get_logger()

# Local imports (after logger is ready)
from dedup import init_db, get_scraped_urls         # noqa: E402
from x_scraper import (                             # noqa: E402
    create_browser_context,
    navigate_to_profile,
    detect_block,
    scrape_account,
)
from logger import log_block                        # noqa: E402
from generate_summary import generate_html           # noqa: E402

# Throttled summary regeneration — at most once every N seconds so _on_batch
# doesn't hammer the disk when pages arrive rapidly.
_last_summary_gen: float = 0.0

def regenerate_summary(force: bool = False, interval: float = 10.0) -> None:
    """Regenerate summary.html, throttled to at most once per *interval* seconds.
    Pass force=True to bypass the throttle (e.g. after an account finishes)."""
    global _last_summary_gen
    now = time.time()
    if not force and (now - _last_summary_gen) < interval:
        return
    try:
        generate_html()
        _last_summary_gen = now
    except Exception as exc:
        log.warning("Failed to regenerate summary.html: %s", exc)

# Auth API scraper (imported here so logger is already set up)
if CFG.USE_AUTH_API:                                # noqa: E402
    from auth_scraper import ensure_session, scrape_account_api, RateLimitError  # noqa: E402

# ──────────────────────────────────────────────────────────────────────────────
# Accounts CSV
# ──────────────────────────────────────────────────────────────────────────────

def load_accounts(csv_path: Path = ACCOUNTS_CSV) -> list[str]:
    if not csv_path.exists():
        log.error("Accounts file not found: %s", csv_path)
        sys.exit(1)

    accounts: list[str] = []
    with open(csv_path, "r", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        headers = [h.strip().lower() for h in (reader.fieldnames or [])]
        if "account_name" in headers:
            for row in reader:
                name = row.get("account_name", "").strip().lstrip("@")
                if name:
                    accounts.append(name)
        else:
            fh.seek(0)
            for line in fh:
                name = line.strip().split(",")[0].strip().lstrip("@")
                if name and name.lower() != "account_name":
                    accounts.append(name)

    if not accounts:
        log.error("No accounts found in %s", csv_path)
        sys.exit(1)
    return accounts

# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────

def _sleep_interruptible(seconds: float) -> None:
    """Sleep in 1-second chunks so Ctrl-C is handled promptly."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        time.sleep(min(1.0, deadline - time.time()))


# ──────────────────────────────────────────────────────────────────────────────
# JSON helpers
# ──────────────────────────────────────────────────────────────────────────────

def _output_path(account: str) -> Path:
    return ROOT_DIR / CFG.OUTPUT_DIR / f"{account}_tweets.json"


def load_existing_tweets(path: Path) -> list[dict]:
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and "tweets" in data:
                return data["tweets"]
        except (json.JSONDecodeError, OSError) as exc:
            log.warning("Could not load %s (%s). Starting fresh.", path, exc)
    return []


def _date_sort_key(tw: dict) -> str:
    """Build a sortable string from the tweet's date+time fields."""
    # Try to reconstruct a comparable datetime from IST date/time
    d = tw.get("date", "")
    t = tw.get("time", "")
    if d and t:
        try:
            dt = datetime.strptime(f"{d} {t}", "%d-%b-%Y %I:%M:%S %p IST")
            return dt.isoformat()
        except Exception:
            pass
    return ""


def _compute_date_range(tweets: list[dict]) -> str:
    """Return ``'24-Feb-2026 → 22-Feb-2026'`` span from sorted tweets."""
    if not tweets:
        return ""
    newest = tweets[0].get("date", "")
    oldest = tweets[-1].get("date", "")
    if newest and oldest:
        return f"{newest} → {oldest}"
    return newest or oldest or ""


def save_tweets(path: Path, account: str, tweets: list[dict], save_json: bool = True, save_csv: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    # Deduplicate by tweetUrl
    seen: set[str] = set()
    unique: list[dict] = []
    for tw in tweets:
        url = tw.get("tweetUrl", "")
        if url and url in seen:
            continue
        seen.add(url)
        unique.append(tw)

    # Sort descending (latest first)
    unique.sort(key=_date_sort_key, reverse=True)

    now_ist = datetime.now(IST).strftime("%d-%b-%Y %I:%M:%S %p IST")

    payload = {
        "account": account,
        "updated_at": now_ist,
        "total_tweets": len(unique),
        "date_range": _compute_date_range(unique),
        "tweets": unique,
    }
    if save_json:
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        tmp.replace(path)
        log.info("Saved %d tweets to JSON → %s", len(unique), path)

    # Also save CSV
    if save_csv:
        csv_path = path.with_suffix(".csv")
        _save_csv(csv_path, unique)
        log.info("Saved %d tweets to CSV → %s", len(unique), csv_path)


def _save_csv(path: Path, tweets: list[dict]) -> None:
    """Write tweets to a CSV file."""
    import csv
    fields = ["text", "date", "time", "displayTime", "tweetUrl", "scraped_at"]
    tmp = path.with_suffix(".csv.tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for tw in tweets:
            writer.writerow(tw)
    tmp.replace(path)


# ──────────────────────────────────────────────────────────────────────────────
# Process one account — Auth API mode
# ──────────────────────────────────────────────────────────────────────────────

def process_account_api(sess: dict, account: str, conn, cfg) -> None:
    """Scrape @account using authenticated GraphQL API (no browser)."""
    out_path = _output_path(account)
    existing_tweets = load_existing_tweets(out_path)
    scraped_urls = get_scraped_urls(conn, account)

    # Callback: merge new tweets with existing and flush to disk after every page
    def _on_batch(new_so_far: list[dict]) -> None:
        save_tweets(out_path, account, new_so_far + existing_tweets, cfg.SAVE_JSON, cfg.SAVE_CSV)
        regenerate_summary()  # throttled — updates HTML as data arrives

    new_tweets = scrape_account_api(sess, account, conn, scraped_urls, cfg, on_batch=_on_batch)

    if new_tweets:
        all_tweets = new_tweets + existing_tweets
        save_tweets(out_path, account, all_tweets, cfg.SAVE_JSON, cfg.SAVE_CSV)
        log.info("@%s: +%d new, %d total.", account, len(new_tweets), len(all_tweets))
    else:
        log.info("@%s: no new tweets found.", account)
        if not out_path.exists():
            save_tweets(out_path, account, existing_tweets, cfg.SAVE_JSON, cfg.SAVE_CSV)

    # Force-regenerate summary.html after every account completes
    regenerate_summary(force=True)


# ──────────────────────────────────────────────────────────────────────────────
# Process one account — Guest DOM mode (original)
# ──────────────────────────────────────────────────────────────────────────────

def process_account(page, account: str, conn, cfg) -> None:
    if not navigate_to_profile(page, account, cfg):
        return

    if detect_block(page, account, ROOT_DIR):
        log.warning("Skipping @%s — blocked / no data.", account)
        return

    out_path = _output_path(account)
    existing_tweets = load_existing_tweets(out_path)
    scraped_urls = get_scraped_urls(conn, account)

    # Callback: merge new tweets with existing and flush to disk after every scroll
    def _on_batch(new_so_far: list[dict]) -> None:
        save_tweets(out_path, account, new_so_far + existing_tweets, cfg.SAVE_JSON, cfg.SAVE_CSV)
        regenerate_summary()  # throttled — updates HTML as data arrives

    new_tweets = scrape_account(page, account, conn, scraped_urls, cfg, on_batch=_on_batch)

    if new_tweets:
        if all(not t.get("text") and not t.get("tweetUrl") for t in new_tweets):
            log_block(ROOT_DIR, account, "All scraped tweets had empty content")

        all_tweets = new_tweets + existing_tweets
        save_tweets(out_path, account, all_tweets, cfg.SAVE_JSON, cfg.SAVE_CSV)
        log.info("@%s: +%d new, %d total.", account, len(new_tweets), len(all_tweets))
    else:
        log.info("@%s: no new tweets found.", account)
        if not out_path.exists():
            save_tweets(out_path, account, existing_tweets, cfg.SAVE_JSON, cfg.SAVE_CSV)

    # Force-regenerate summary.html after every account completes
    regenerate_summary(force=True)


# ──────────────────────────────────────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scrape tweets from X/Twitter profiles.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python main.py                          Scrape all accounts in accounts.csv (once)\n"
            "  python main.py --account_name BBCWorld   Scrape @BBCWorld only\n"
            "  CONTINUOUS=true in .env                 Keep looping through all accounts\n"
        ),
    )
    parser.add_argument(
        "--account_name",
        default=None,
        help="Scrape a single account instead of all accounts in accounts.csv.",
    )
    return parser


# ──────────────────────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    single = args.account_name.lstrip("@") if args.account_name else None

    if single:
        accounts = [single]
        continuous = False
        log.info("Mode: single account → @%s", single)
    else:
        accounts = load_accounts()
        continuous = CFG.CONTINUOUS
        log.info("Mode: all accounts from %s (%d accounts)", ACCOUNTS_CSV.name, len(accounts))

    log.info("─" * 56)
    log.info("Accounts     : %s", ", ".join(f"@{a}" for a in accounts))
    log.info("Scrape mode  : %s", "Auth API (full history)" if CFG.USE_AUTH_API else "Guest DOM")
    log.info("Headless     : %s", CFG.HEADLESS)
    log.info("Continuous   : %s", continuous)
    log.info("Human mode   : %s", CFG.HUMAN_MODE)
    log.info("Proxy        : %s", "enabled" if CFG.PROXY_ENABLED else "disabled")
    log.info("Output dir   : %s", CFG.OUTPUT_DIR)
    if CFG.USE_AUTH_API and CFG.SCRAPE_FROM_YEAR:
        log.info("From year    : %d", CFG.SCRAPE_FROM_YEAR)
    log.info("─" * 56)

    # Generate summary.html at startup so the dashboard is immediately current
    regenerate_summary(force=True)

    conn = init_db(DB_PATH)

    stop_flag = False

    def _signal_handler(sig, frame):
        nonlocal stop_flag
        log.info("Interrupt received — finishing current account…")
        stop_flag = True

    signal.signal(signal.SIGINT, _signal_handler)
    try:
        signal.signal(signal.SIGBREAK, _signal_handler)
    except AttributeError:
        pass

    # ── AUTH API MODE ─────────────────────────────────────────────────────────
    if CFG.USE_AUTH_API:
        sess = ensure_session(CFG)
        try:
            cycle = 0
            while True:
                cycle += 1
                log.info("═══ Scrape cycle %d (Auth API) ═══", cycle)
                for idx, account in enumerate(accounts):
                    if stop_flag:
                        break
                    log.info("── Processing @%s ──", account)
                    try:
                        process_account_api(sess, account, conn, CFG)
                    except RateLimitError as exc:
                        log.warning(
                            "Rate-limited on @%s — cooling down for %ds before continuing…",
                            account, CFG.RATE_LIMIT_COOLDOWN,
                        )
                        log_block(ROOT_DIR, account, f"RateLimitError: {exc}")
                        _sleep_interruptible(CFG.RATE_LIMIT_COOLDOWN)
                    except Exception as exc:
                        log.error("Error scraping @%s: %s", account, exc, exc_info=True)
                        log_block(ROOT_DIR, account, f"Exception: {exc}")
                    # Polite inter-account delay (skip after last account)
                    if not stop_flag and idx < len(accounts) - 1:
                        delay = random.uniform(CFG.ACCOUNT_DELAY_MIN, CFG.ACCOUNT_DELAY_MAX)
                        log.info("Waiting %.0fs before next account…", delay)
                        _sleep_interruptible(delay)
                if not continuous or stop_flag:
                    break
                poll = CFG.POLL_INTERVAL + random.uniform(-5, 10)
                log.info("Waiting %.0f s before next cycle…", poll)
                deadline = time.time() + poll
                while time.time() < deadline:
                    if stop_flag:
                        break
                    time.sleep(1)
        finally:
            conn.close()
        log.info("Done.")
        return

    # ── GUEST DOM MODE (original, untouched) ──────────────────────────────────
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        log.error(
            "Playwright is not installed. Run:\n"
            "  pip install playwright && playwright install chromium"
        )
        sys.exit(1)

    with sync_playwright() as pw:
        browser, context, page = create_browser_context(pw, CFG)

        try:
            cycle = 0
            while True:
                cycle += 1
                log.info("═══ Scrape cycle %d ═══", cycle)

                for account in accounts:
                    if stop_flag:
                        break
                    log.info("── Processing @%s ──", account)
                    try:
                        process_account(page, account, conn, CFG)
                    except Exception as exc:
                        log.error("Error scraping @%s: %s", account, exc, exc_info=True)
                        log_block(ROOT_DIR, account, f"Exception: {exc}")

                if not continuous or stop_flag:
                    break

                poll = CFG.POLL_INTERVAL + random.uniform(-5, 10)
                log.info("Waiting %.0f s before next cycle…", poll)
                deadline = time.time() + poll
                while time.time() < deadline:
                    if stop_flag:
                        break
                    time.sleep(1)

        finally:
            browser.close()
            conn.close()

    log.info("Done.")


if __name__ == "__main__":
    main()
