"""
utils/output.py
===============
JSON / CSV save & load helpers for tweet output files.

Shared by both main.py (sync) and main_async.py (async) entry points.
"""

from __future__ import annotations

import csv
import json
import logging
from datetime import datetime
from pathlib import Path

from config.settings import ROOT_DIR, IST

log = logging.getLogger("xscraper")


# ──────────────────────────────────────────────────────────────────────────────
# Path helper
# ──────────────────────────────────────────────────────────────────────────────

def output_path(account: str, output_dir: str = "output") -> Path:
    """Return the JSON output path for an account."""
    return ROOT_DIR / output_dir / f"{account}_tweets.json"


# ──────────────────────────────────────────────────────────────────────────────
# Load / Save
# ──────────────────────────────────────────────────────────────────────────────

def load_existing_tweets(path: Path) -> list[dict]:
    """Load the tweet list from an existing JSON output file."""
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


def save_tweets(
    path: Path,
    account: str,
    tweets: list[dict],
    save_json: bool = True,
    save_csv: bool = True,
) -> None:
    """Deduplicate, sort, and write tweets to JSON + optional CSV."""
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

    if save_csv:
        csv_path = path.with_suffix(".csv")
        _save_csv(csv_path, unique)
        log.info("Saved %d tweets to CSV → %s", len(unique), csv_path)


def _save_csv(path: Path, tweets: list[dict]) -> None:
    """Write tweets to a CSV file."""
    fields = ["text", "date", "time", "displayTime", "tweetUrl", "scraped_at"]
    tmp = path.with_suffix(".csv.tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for tw in tweets:
            writer.writerow(tw)
    tmp.replace(path)
