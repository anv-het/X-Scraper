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
from typing import List, Dict, Any, Optional

from config.settings import ROOT_DIR, IST, CFG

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

    # Score tweets if ranking is enabled (fast, incremental)
    if CFG.ENABLE_RANKING:
        try:
            from ranking.hooks import on_new_tweets
            # Only score the newest tweets (first 50) for performance
            to_score = unique[:50]
            scored = on_new_tweets(account, to_score)
            # Merge scores back
            score_map = {t.get("tweetUrl"): t.get("top_score", 0) for t in scored}
            for tw in unique:
                url = tw.get("tweetUrl", "")
                if url in score_map:
                    tw["_temp_score"] = score_map[url]
        except Exception as e:
            log.warning("Ranking during save failed: %s", e)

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

    # Update ranked.json immediately after saving tweets
    if CFG.ENABLE_RANKING:
        try:
            from ranking.ranker import rank_and_save
            rank_and_save()
        except Exception as e:
            log.debug("Ranked.json update skipped: %s", e)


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


# ──────────────────────────────────────────────────────────────────────────────
# Ranking Integration
# ──────────────────────────────────────────────────────────────────────────────

def score_and_rank_tweets(
    account: str,
    new_tweets: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """
    Score newly fetched tweets if ranking is enabled.

    Args:
        account: Account handle
        new_tweets: List of newly fetched tweets

    Returns:
        List of tweets (with scores if ranking enabled, unchanged otherwise)
    """
    if not CFG.ENABLE_RANKING or not new_tweets:
        return new_tweets

    try:
        from ranking.ranker import score_new_tweets
        return score_new_tweets(account, new_tweets)
    except ImportError as e:
        log.warning("Ranking module not available: %s", e)
        return new_tweets
    except Exception as e:
        log.error("Failed to score tweets: %s", e)
        return new_tweets


def update_ranked_json(force_rescore: bool = False) -> Optional[Path]:
    """
    Update the global ranked.json file.

    Called periodically or after scraping to update rankings.

    Args:
        force_rescore: If True, rescore all tweets instead of using cache

    Returns:
        Path to ranked.json if successful, None otherwise
    """
    if not CFG.ENABLE_RANKING:
        return None

    try:
        from ranking.ranker import rank_and_save
        return rank_and_save(force_rescore=force_rescore)
    except ImportError as e:
        log.warning("Ranking module not available: %s", e)
        return None
    except Exception as e:
        log.error("Failed to update rankings: %s", e)
        return None


def get_top_ranked_tweets(limit: int = 100) -> List[Dict[str, Any]]:
    """
    Get the top ranked tweets from ranked.json.

    Args:
        limit: Maximum number of tweets to return

    Returns:
        List of top ranked tweets
    """
    ranked_path = ROOT_DIR / "ranked.json"

    if not ranked_path.exists():
        return []

    try:
        with open(ranked_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            tweets = data.get("tweets", [])
            return tweets[:limit]
    except (json.JSONDecodeError, OSError) as e:
        log.warning("Could not load ranked tweets: %s", e)
        return []
