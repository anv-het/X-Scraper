"""
main_async.py
=============
Optimized async entry point for the X scraper.

Replaces the sequential main.py loop with:
  - asyncio event loop
  - Priority tier scheduling (high/medium/low accounts)
  - Concurrent workers with semaphore (controlled parallelism)
  - Session pool with automatic rotation
  - Redis-backed since-ID dedup (fast, concurrent-safe)
  - Human-like jitter on all timings
  - Soft-block detection + session pause/rotate
  - Graceful shutdown on Ctrl+C

Usage:
    python main_async.py                        Poll all accounts continuously
    python main_async.py --account BBCWorld     Poll a single account
    python main_async.py --once                 Single pass, then exit

The old main.py still works for guest DOM mode and single-session auth.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import random
import signal
import sys
import time
from datetime import datetime
from pathlib import Path

# ──────────────────────────────────────────────────────────────────────────────
# Project imports
# ──────────────────────────────────────────────────────────────────────────────
from config.settings import (
    ROOT_DIR, ACCOUNTS_CSV, IST,
    env, env_bool, env_int, env_float,
)
from utils.logger import setup_logging, get_logger
from utils.output import output_path, load_existing_tweets, save_tweets
from core.session_pool import SessionPool
from core.scheduler import (
    classify_tier, group_by_tier,
    TIER_INTERVALS, TIER_LABELS,
)
from core.proxy_manager import ProxyManager
from db.redis_store import RedisStore
from db.sqlite_store import init_db, mark_url_scraped, get_scraped_urls
from config.accounts_auth import load_all_x_credentials

# ── Async-specific config from env ────────────────────────────────────────────
MAX_CONCURRENCY   = env_int("ASYNC_MAX_CONCURRENCY", 5)
TWEET_FETCH_COUNT = env_int("ASYNC_TWEET_COUNT", 5)
MAX_POLL_PAGES    = env_int("ASYNC_MAX_POLL_PAGES", 1)
REDIS_URL         = env("REDIS_URL", "redis://localhost:6379/0")
OUTPUT_DIR        = env("OUTPUT_DIR", "output")
SAVE_JSON         = env_bool("SAVE_JSON", True)
SAVE_CSV          = env_bool("SAVE_CSV", False)
LOG_LEVEL         = env("LOG_LEVEL", "INFO")

# ── Logger ────────────────────────────────────────────────────────────────────
LOGS_DIR = ROOT_DIR / "logs"
setup_logging(LOG_LEVEL, LOGS_DIR)
log = get_logger()

# ── Late import (after logger) ────────────────────────────────────────────────
from scrapers.async_fetcher import AsyncFetcher  # noqa: E402


def _refresh_dashboard():
    """Regenerate dashboard HTML so the browser auto-refresh picks up new tweets."""
    try:
        # Update rankings if enabled (before dashboard refresh)
        from utils.output import update_ranked_json
        update_ranked_json()
    except Exception as exc:
        log.debug("[ranking] Update failed: %s", exc)

    try:
        from dashboard.generate_summary import generate_html
        generate_html()
    except Exception as exc:
        log.debug("[dashboard] Refresh failed: %s", exc)


# ══════════════════════════════════════════════════════════════════════════════
# Accounts
# ══════════════════════════════════════════════════════════════════════════════

def load_accounts() -> list[str]:
    """
    Load accounts to scrape.  Priority:
      1. ACCOUNTS env var (comma-separated handles)
      2. accounts.csv file (backward compat)
    """
    # Try .env first
    accounts_env = env("ACCOUNTS", "")
    if accounts_env.strip():
        accounts = [h.strip().lstrip("@") for h in accounts_env.split(",") if h.strip()]
        if accounts:
            log.info("Loaded %d accounts from ACCOUNTS env var.", len(accounts))
            return accounts

    # Fallback to CSV
    if not ACCOUNTS_CSV.exists():
        log.error("No accounts configured! Set ACCOUNTS in .env or create accounts.csv")
        sys.exit(1)
    accounts: list[str] = []
    with open(ACCOUNTS_CSV, encoding="utf-8-sig") as fh:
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
    log.info("Loaded %d accounts from accounts.csv.", len(accounts))
    return accounts


# ══════════════════════════════════════════════════════════════════════════════
# Core: process one account (called by workers)
# ══════════════════════════════════════════════════════════════════════════════

async def process_account(
    account: str,
    fetcher: AsyncFetcher,
    rstore: RedisStore,
    sqlite_conn,
    semaphore: asyncio.Semaphore,
) -> int:
    """
    Fetch latest tweets for one account.
    Returns the number of NEW tweets found.
    """
    async with semaphore:
        since_id = rstore.get_last_tweet_id(account)
        sticky = rstore.get_sticky_session(account)

        log.debug("[worker] @%s — since_id=%s, session=%s", account, since_id, sticky)

        new_tweets = await fetcher.fetch_latest(
            account,
            since_id=since_id,
            max_pages=MAX_POLL_PAGES,
            preferred_session=sticky,
        )

        if not new_tweets:
            rstore.update_last_checked(account)
            return 0

        max_id = max(new_tweets, key=lambda t: int(t.get("tweet_id", "0")))
        rstore.set_last_tweet_id(account, max_id["tweet_id"])
        rstore.update_last_checked(account)

        bulk_items = []
        for tw in new_tweets:
            url = tw.get("tweetUrl", "")
            if url:
                bulk_items.append((url, account))
                mark_url_scraped(sqlite_conn, url, account)
        if bulk_items:
            rstore.mark_seen_bulk(bulk_items)

        out = output_path(account)
        existing = load_existing_tweets(out)
        all_tweets = new_tweets + existing
        save_tweets(out, account, all_tweets)

        log.info("@%s: +%d new tweets (total: %d)", account, len(new_tweets), len(all_tweets))
        return len(new_tweets)


# ══════════════════════════════════════════════════════════════════════════════
# Tier Runner
# ══════════════════════════════════════════════════════════════════════════════

async def tier_runner(
    tier: int,
    accounts: list[str],
    fetcher: AsyncFetcher,
    rstore: RedisStore,
    sqlite_conn,
    semaphore: asyncio.Semaphore,
    stop_event: asyncio.Event,
):
    interval_min, interval_max = TIER_INTERVALS[tier]
    tier_label = TIER_LABELS[tier]

    log.info(
        "[tier-%d/%s] Starting — %d accounts, interval %d-%ds",
        tier, tier_label, len(accounts), interval_min, interval_max,
    )

    cycle = 0
    try:
      while not stop_event.is_set():
        # If all sessions are paused, wait (but remain cancellable)
        resume_wait = fetcher.pool.soonest_resume()
        if resume_wait > 0:
            log.info(
                "[tier-%d/%s] All sessions paused — waiting %.0fs (cancellable)",
                tier, tier_label, resume_wait,
            )
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=resume_wait + 2)
                break  # stop_event was set
            except asyncio.TimeoutError:
                pass  # session should be ready now

        cycle += 1
        shuffled = list(accounts)
        random.shuffle(shuffled)

        log.info(
            "[tier-%d/%s] ─── Cycle %d ─── (%d accounts)",
            tier, tier_label, cycle, len(shuffled),
        )

        tasks = [
            asyncio.create_task(
                process_account(acc, fetcher, rstore, sqlite_conn, semaphore),
                name=f"@{acc}",
            )
            for acc in shuffled
        ]

        done, pending = await asyncio.wait(
            tasks,
            return_when=asyncio.ALL_COMPLETED,
            timeout=interval_max * 3,
        )

        for t in pending:
            t.cancel()

        total_new = 0
        for t in done:
            try:
                total_new += t.result()
            except asyncio.CancelledError:
                pass
            except Exception as e:
                log.error("[tier-%d] Task error: %s", tier, e)

        if total_new > 0:
            log.info("[tier-%d/%s] Cycle %d done — %d new tweets total", tier, tier_label, cycle, total_new)
            # Regenerate dashboard so new tweets appear immediately
            _refresh_dashboard()

        if stop_event.is_set():
            break

        wait = random.uniform(interval_min, interval_max)
        if random.random() < 0.1:
            wait += random.uniform(3, 8)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=wait)
        except asyncio.TimeoutError:
            pass

    except asyncio.CancelledError:
        # Fast shutdown — cancel any sub-tasks still running
        pass

    log.info("[tier-%d/%s] Stopped.", tier, tier_label)


# ══════════════════════════════════════════════════════════════════════════════
# Single-pass mode (--once)
# ══════════════════════════════════════════════════════════════════════════════

async def run_once(
    accounts: list[str],
    fetcher: AsyncFetcher,
    rstore: RedisStore,
    sqlite_conn,
    semaphore: asyncio.Semaphore,
):
    shuffled = list(accounts)
    random.shuffle(shuffled)

    log.info("[once] Processing %d accounts …", len(shuffled))
    tasks = [
        asyncio.create_task(
            process_account(acc, fetcher, rstore, sqlite_conn, semaphore),
            name=f"@{acc}",
        )
        for acc in shuffled
    ]

    results = await asyncio.gather(*tasks, return_exceptions=True)
    total_new = 0
    errors = 0
    for r in results:
        if isinstance(r, Exception):
            errors += 1
            log.error("[once] Task exception: %s", r)
        elif isinstance(r, int):
            total_new += r

    log.info("[once] Complete — %d new tweets, %d errors", total_new, errors)


# ══════════════════════════════════════════════════════════════════════════════
# Main
# ══════════════════════════════════════════════════════════════════════════════

async def async_main(args) -> None:
    if args.account:
        all_accounts = [args.account.lstrip("@")]
    else:
        all_accounts = load_accounts()

    if not all_accounts:
        log.error("No accounts to process.")
        return

    tiers = group_by_tier(all_accounts)

    log.info("═" * 60)
    log.info("  ASYNC OPTIMIZED X SCRAPER")
    log.info("═" * 60)
    log.info("Accounts     : %d total", len(all_accounts))
    log.info("  Tier 1 (HIGH)   : %d — %s", len(tiers[1]), ", ".join(f"@{a}" for a in tiers[1][:5]) + ("…" if len(tiers[1]) > 5 else ""))
    log.info("  Tier 2 (MEDIUM) : %d — %s", len(tiers[2]), ", ".join(f"@{a}" for a in tiers[2][:5]) + ("…" if len(tiers[2]) > 5 else ""))
    log.info("  Tier 3 (LOW)    : %d — %s", len(tiers[3]), ", ".join(f"@{a}" for a in tiers[3][:5]) + ("…" if len(tiers[3]) > 5 else ""))
    log.info("Concurrency  : %d workers", MAX_CONCURRENCY)
    log.info("Fetch count  : %d tweets/request", TWEET_FETCH_COUNT)
    log.info("Redis        : %s", REDIS_URL)
    log.info("Mode         : %s", "single pass" if args.once else "continuous 24/7 polling")

    # ── Init Proxy Manager ────────────────────────────────────────────────
    proxy_mgr = ProxyManager.from_env()
    log.info("Proxy        : %s (%d proxies, %d available)",
             "ENABLED" if proxy_mgr.enabled else "DISABLED",
             proxy_mgr.total_count, proxy_mgr.available_count)

    # Show X auth accounts
    x_creds = load_all_x_credentials()
    if x_creds:
        log.info("X Auth Accts : %d — %s", len(x_creds), ", ".join(f"@{c.username}" for c in x_creds))
    log.info("═" * 60)

    # ── Init session pool ─────────────────────────────────────────────────
    pool = SessionPool()

    sessions_dir = ROOT_DIR / "sessions"
    # No longer assign proxies to sessions — ProxyManager handles all proxy logic
    sessions_loaded = pool.load_from_directory(sessions_dir, proxies=None)

    if sessions_loaded == 0:
        # Fall back to single session.json in sessions/
        session_file = sessions_dir / "session.json"
        if not session_file.exists():
            # Also try root for backward compatibility
            session_file = ROOT_DIR / "session.json"
        if not pool.load_single_session(session_file, proxy=None):
            log.error(
                "No session files found! Run main.py with USE_AUTH_API=true "
                "first to create session.json via browser login."
            )
            return

    log.info("Session pool: %d session(s) loaded", pool.session_count)
    log.info(pool.status_summary())

    # ── Proxy health check (non-blocking, best-effort) ────────────────────
    if proxy_mgr.enabled and proxy_mgr.total_count > 0:
        log.info("Running proxy health check …")
        alive, dead = await proxy_mgr.health_check("https://httpbin.org/ip")
        if dead > 0:
            log.warning(
                "Proxy health check: %d alive, %d banned (banned → auto-recover after cooldown, "
                "meanwhile direct fallback active)",
                alive, dead,
            )
        else:
            log.info("Proxy health check: all %d proxies healthy", alive)
        log.info("\n%s", proxy_mgr.status_summary())

    # ── Init Redis ────────────────────────────────────────────────────────
    try:
        rstore = RedisStore(REDIS_URL)
        log.info("Redis connected at %s", REDIS_URL)
    except Exception as e:
        log.error("Redis connection failed: %s", e)
        log.error("Make sure Redis is running. Install: https://redis.io/download")
        return

    # ── Init SQLite (backward compat with dashboard) ──────────────────────
    db_path = ROOT_DIR / "scraper.db"
    sqlite_conn = init_db(db_path)

    # ── Semaphore + stop event ────────────────────────────────────────────
    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    _active_tasks: list[asyncio.Task] = []  # filled later with tier runners
    _shutdown_hits = [0]

    def _on_signal():
        _shutdown_hits[0] += 1
        if _shutdown_hits[0] == 1:
            log.info("Shutdown signal received — stopping gracefully …")
            stop_event.set()
            for t in _active_tasks:
                t.cancel()
        else:
            log.info("Force shutdown — exiting now.")
            import os
            os._exit(1)

    try:
        loop.add_signal_handler(signal.SIGINT, _on_signal)
        loop.add_signal_handler(signal.SIGTERM, _on_signal)
    except NotImplementedError:
        signal.signal(signal.SIGINT, lambda *_: _on_signal())
        try:
            signal.signal(signal.SIGBREAK, lambda *_: _on_signal())
        except AttributeError:
            pass

    # ── Run ───────────────────────────────────────────────────────────────
    async with AsyncFetcher(pool, tweet_count=TWEET_FETCH_COUNT, proxy_manager=proxy_mgr) as fetcher:
        if args.once:
            await run_once(all_accounts, fetcher, rstore, sqlite_conn, semaphore)
        else:
            runners = []
            for tier_num in (1, 2, 3):
                accs = tiers[tier_num]
                if accs:
                    runners.append(
                        asyncio.create_task(
                            tier_runner(
                                tier_num, accs, fetcher, rstore,
                                sqlite_conn, semaphore, stop_event,
                            ),
                            name=f"tier-{tier_num}",
                        )
                    )

            if not runners:
                log.error("No tier runners started — check accounts.csv")
                return

            _active_tasks.extend(runners)
            log.info("All tier runners started. Press Ctrl+C to stop (twice to force).")

            # Regenerate dashboard once at startup
            _refresh_dashboard()

            await asyncio.gather(*runners, return_exceptions=True)

    # ── Cleanup ───────────────────────────────────────────────────────────
    sqlite_conn.close()
    rstore.close()
    log.info("Shutdown complete.")


def main():
    parser = argparse.ArgumentParser(
        description="Async optimized X (Twitter) scraper with priority tiers.",
    )
    parser.add_argument(
        "--account", "-a", default=None,
        help="Scrape a single account instead of all in accounts.csv",
    )
    parser.add_argument(
        "--once", action="store_true",
        help="Single pass through all accounts, then exit (no continuous polling)",
    )
    args = parser.parse_args()
    asyncio.run(async_main(args))


if __name__ == "__main__":
    main()
