"""
login_all.py
============
Log in with ALL X accounts defined in .env and save a separate session
file for each one under sessions/.

  Usage:
      python login_all.py              Log in with all accounts
      python login_all.py --index 2    Log in with account #2 only
      python login_all.py --list       Show detected credentials

After login, each account gets:
    sessions/session_1_anv97186.json
    sessions/session_2_Anvtech_scraper.json
    ...

These are automatically picked up by main_async.py's SessionPool.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import random
from pathlib import Path

# ── Project imports ───────────────────────────────────────────────────────────
from config.settings import ROOT_DIR, CFG
from config.accounts_auth import load_all_x_credentials, XCredential
from utils.logger import setup_logging, get_logger

setup_logging("INFO", ROOT_DIR / "logs")
log = get_logger()


def login_account(cred: XCredential, proxies: list[str] | None = None) -> bool:
    """
    Run the Playwright login flow for one account and save its session file.
    Returns True on success.
    """
    from scrapers.auth_scraper import _playwright_login, _session_is_valid, _discover_query_ids

    session_dir = ROOT_DIR / "sessions"
    session_dir.mkdir(parents=True, exist_ok=True)
    session_path = session_dir / cred.session_filename

    # Check if a valid session already exists
    if session_path.exists():
        try:
            with open(session_path, encoding="utf-8") as fh:
                existing = json.load(fh)
            if _session_is_valid(existing):
                log.info(
                    "[%d/%s] Session already exists and is valid — skipping login.",
                    cred.index, cred.username,
                )
                return True
        except Exception:
            pass

    log.info("=" * 60)
    log.info("  Logging in account %d: @%s", cred.index, cred.username)
    log.info("  Email: %s", cred.email or "(not set)")
    if proxies:
        log.info("  Proxies available: %d", len(proxies))
    log.info("=" * 60)

    try:
        sess = _playwright_login(
            username=cred.username,
            password=cred.password,
            email=cred.email,
            test_account=CFG.X_TEST_ACCOUNT or "BBCWorld",
        )
    except Exception as e:
        log.error("[%d/%s] Login FAILED: %s", cred.index, cred.username, e)
        return False

    if not _session_is_valid(sess):
        log.error("[%d/%s] Login returned invalid session (no auth_token).", cred.index, cred.username)
        return False

    # Discover query IDs if not captured during login
    if "UserTweets" not in sess.get("query_ids", {}):
        log.info("[%d/%s] Discovering query IDs from JS bundles …", cred.index, cred.username)
        discovered = _discover_query_ids(sess)
        if discovered:
            sess.setdefault("query_ids", {}).update(discovered)

    # Save session file
    tmp = session_path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(sess, fh, indent=2)
    tmp.replace(session_path)
    log.info("[%d/%s] Session saved → %s", cred.index, cred.username, session_path)

    # Cooldown between logins to avoid suspicious activity
    cooldown = random.uniform(15, 30)
    log.info("Cooling down %.0fs before next login …", cooldown)
    time.sleep(cooldown)

    return True


def main():
    parser = argparse.ArgumentParser(
        description="Log in with all X accounts and create sessions.",
    )
    parser.add_argument(
        "--index", "-i", type=int, default=None,
        help="Log in with only this account index (1-based).",
    )
    parser.add_argument(
        "--list", "-l", action="store_true",
        help="Show all detected credentials and exit.",
    )
    parser.add_argument(
        "--force", "-f", action="store_true",
        help="Force re-login even if a valid session exists.",
    )
    args = parser.parse_args()

    creds = load_all_x_credentials()
    if not creds:
        log.error("No X credentials found in .env!")
        log.info("Add credentials using X_ACCOUNT_N_USERNAME/PASSWORD/EMAIL format.")
        sys.exit(1)

    log.info("Found %d X account(s) in .env:", len(creds))
    for c in creds:
        session_file = ROOT_DIR / "sessions" / c.session_filename
        exists = "✓ session exists" if session_file.exists() else "✗ no session"
        log.info("  [%d] @%-20s  email=%-30s  %s", c.index, c.username, c.email, exists)

    if args.list:
        return

    # Get proxy list
    proxies = [p.strip() for p in CFG.PROXIES if p.strip()] if CFG.PROXY_ENABLED else None

    # Filter by index if specified
    if args.index is not None:
        creds = [c for c in creds if c.index == args.index]
        if not creds:
            log.error("No credential found at index %d.", args.index)
            sys.exit(1)

    # Force re-login: delete existing sessions
    if args.force:
        for c in creds:
            session_file = ROOT_DIR / "sessions" / c.session_filename
            if session_file.exists():
                session_file.unlink()
                log.info("Deleted existing session for @%s", c.username)

    # Login each account
    success_count = 0
    fail_count = 0
    for cred in creds:
        ok = login_account(cred, proxies)
        if ok:
            success_count += 1
        else:
            fail_count += 1

    log.info("=" * 60)
    log.info("  RESULTS: %d success, %d failed, %d total", success_count, fail_count, len(creds))
    log.info("=" * 60)

    if success_count > 0:
        log.info("")
        log.info("  Next step: run  python main_async.py")
        log.info("  The session pool will auto-load all %d sessions.", success_count)
        log.info("")

    if fail_count > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
