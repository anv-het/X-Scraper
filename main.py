#!/usr/bin/env python3
"""
X (Twitter) Profile Scraper — Sync Entry Point
================================================

Usage:
    python main.py                          Scrape ALL accounts from accounts.csv once
    python main.py --account_name BBCWorld  Scrape a single account once
    Set CONTINUOUS=true in .env to keep polling on a loop.

Supports two scrape modes (controlled by USE_AUTH_API in .env):
    - Guest DOM scraping via Playwright (default, ~2 days history)
    - Authenticated GraphQL API (full tweet history, much faster)
"""

from __future__ import annotations

import argparse
import csv
import random
import signal
import sys
import time
from pathlib import Path

# ──────────────────────────────────────────────────────────────────────────────
# Project imports
# ──────────────────────────────────────────────────────────────────────────────
from config.settings import CFG, ROOT_DIR, ACCOUNTS_CSV, DB_PATH, IST
from utils.logger import setup_logging, get_logger, log_block
from utils.output import output_path, load_existing_tweets, save_tweets, update_ranked_json
from db.sqlite_store import init_db, get_scraped_urls

# ── Logger init (must happen before other local imports that call get_logger)
LOGS_DIR = ROOT_DIR / "logs"
setup_logging(CFG.LOG_LEVEL, LOGS_DIR)
log = get_logger()

# DOM scraper (always available for guest mode)
from scrapers.dom_scraper import (                  # noqa: E402
    create_browser_context,
    navigate_to_profile,
    detect_block,
    scrape_account,
)

# Auth API scraper (imported only when configured)
if CFG.USE_AUTH_API:
    from scrapers.auth_scraper import (             # noqa: E402
        ensure_session,
        scrape_account_api,
        RateLimitError,
    )


# ──────────────────────────────────────────────────────────────────────────────
# Dashboard / Rankings Refresh
# ──────────────────────────────────────────────────────────────────────────────

def _refresh_dashboard_and_rankings():
    """Update rankings and regenerate dashboard HTML."""
    # Update rankings if enabled
    try:
        update_ranked_json()
    except Exception as exc:
        log.debug("[ranking] Update failed: %s", exc)

    # Regenerate dashboard
    try:
        from dashboard.generate_summary import generate_html
        generate_html()
    except Exception as exc:
        log.debug("[dashboard] Refresh failed: %s", exc)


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
# Process one account — Auth API mode
# ──────────────────────────────────────────────────────────────────────────────

def process_account_api(sess: dict, account: str, conn, cfg) -> None:
    """Scrape @account using authenticated GraphQL API (no browser)."""
    out_path = output_path(account)
    existing_tweets = load_existing_tweets(out_path)
    scraped_urls = get_scraped_urls(conn, account)

    def _on_batch(new_so_far: list[dict]) -> None:
        save_tweets(out_path, account, new_so_far + existing_tweets, cfg.SAVE_JSON, cfg.SAVE_CSV)

    new_tweets = scrape_account_api(sess, account, conn, scraped_urls, cfg, on_batch=_on_batch)

    if new_tweets:
        all_tweets = new_tweets + existing_tweets
        save_tweets(out_path, account, all_tweets, cfg.SAVE_JSON, cfg.SAVE_CSV)
        log.info("@%s: +%d new, %d total.", account, len(new_tweets), len(all_tweets))
    else:
        log.info("@%s: no new tweets found.", account)
        if not out_path.exists():
            save_tweets(out_path, account, existing_tweets, cfg.SAVE_JSON, cfg.SAVE_CSV)


# ──────────────────────────────────────────────────────────────────────────────
# Process one account — Guest DOM mode (original)
# ──────────────────────────────────────────────────────────────────────────────

def process_account_dom(page, account: str, conn, cfg) -> None:
    if not navigate_to_profile(page, account, cfg):
        return

    if detect_block(page, account):
        log.warning("Skipping @%s — blocked / no data.", account)
        return

    out_path = output_path(account)
    existing_tweets = load_existing_tweets(out_path)
    scraped_urls = get_scraped_urls(conn, account)

    def _on_batch(new_so_far: list[dict]) -> None:
        save_tweets(out_path, account, new_so_far + existing_tweets, cfg.SAVE_JSON, cfg.SAVE_CSV)

    new_tweets = scrape_account(page, account, conn, scraped_urls, cfg, on_batch=_on_batch)

    if new_tweets:
        if all(not t.get("text") and not t.get("tweetUrl") for t in new_tweets):
            log_block(LOGS_DIR, account, "All scraped tweets had empty content")

        all_tweets = new_tweets + existing_tweets
        save_tweets(out_path, account, all_tweets, cfg.SAVE_JSON, cfg.SAVE_CSV)
        log.info("@%s: +%d new, %d total.", account, len(new_tweets), len(all_tweets))
    else:
        log.info("@%s: no new tweets found.", account)
        if not out_path.exists():
            save_tweets(out_path, account, existing_tweets, cfg.SAVE_JSON, cfg.SAVE_CSV)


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

    # ── AUTH API MODE ─────────────────────────────────────────────────────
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
                        log_block(LOGS_DIR, account, f"RateLimitError: {exc}")
                        _sleep_interruptible(CFG.RATE_LIMIT_COOLDOWN)
                    except Exception as exc:
                        log.error("Error scraping @%s: %s", account, exc, exc_info=True)
                        log_block(LOGS_DIR, account, f"Exception: {exc}")
                    if not stop_flag and idx < len(accounts) - 1:
                        delay = random.uniform(CFG.ACCOUNT_DELAY_MIN, CFG.ACCOUNT_DELAY_MAX)
                        log.info("Waiting %.0fs before next account…", delay)
                        _sleep_interruptible(delay)
                # Refresh dashboard and rankings after each cycle
                _refresh_dashboard_and_rankings()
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

    # ── GUEST DOM MODE (Playwright) ───────────────────────────────────────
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
                        process_account_dom(page, account, conn, CFG)
                    except Exception as exc:
                        log.error("Error scraping @%s: %s", account, exc, exc_info=True)
                        log_block(LOGS_DIR, account, f"Exception: {exc}")

                # Refresh dashboard and rankings after each cycle
                _refresh_dashboard_and_rankings()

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
