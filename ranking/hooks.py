"""
ranking/hooks.py
================
Integration hooks for the X-Scraper.

These functions are called from the main scraper modules to integrate
ranking functionality with minimal code changes.

Usage:
    from ranking.hooks import on_tweets_saved, on_scraping_complete
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import List, Dict, Any, Optional

log = logging.getLogger("xscraper.ranking")


def is_ranking_enabled() -> bool:
    """Check if ranking is enabled in config."""
    try:
        from ranking.config import RCFG
        return RCFG.ENABLED
    except ImportError:
        return False


def on_new_tweets(account: str, tweets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Hook called when new tweets are fetched.

    Scores the tweets immediately for real-time ranking awareness.
    Relevance calculation follows configured ranking mode
    (keywords, embeddings, or both).

    Args:
        account: Account handle
        tweets: List of newly fetched tweet dicts

    Returns:
        List of tweets with top_score and account fields added
    """
    if not is_ranking_enabled() or not tweets:
        return tweets

    try:
        from ranking.ranker import get_ranker

        ranker = get_ranker()
        scored = ranker.update_with_new_tweets(account, tweets)

        # Log scoring summary
        if scored:
            scores = [t.get("top_score", 0) for t in scored]
            avg_score = sum(scores) / len(scores)
            max_score = max(scores)
            log.info(
                "[RANKING] @%s: %d tweets scored (avg: %.1f, max: %.1f)",
                account, len(scored), avg_score, max_score
            )

            # Log high-scoring tweets
            for tweet in scored:
                score = tweet.get("top_score", 0)
                if score >= 50:
                    text_preview = tweet.get("text", "")[:60]
                    log.info(
                        "[RANKING] HIGH %.1f @%s: %s...",
                        score, account, text_preview
                    )

        return scored

    except Exception as e:
        log.debug("Failed to score new tweets: %s", e)
        return tweets


def on_scraping_complete() -> Optional[Path]:
    """
    Hook called after a full scraping cycle completes.

    Updates the global ranked.json with all tweets.

    Returns:
        Path to ranked.json if successful
    """
    if not is_ranking_enabled():
        return None

    try:
        from ranking.ranker import rank_and_save
        return rank_and_save()
    except Exception as e:
        log.warning("Failed to update rankings: %s", e)
        return None


def on_dashboard_refresh() -> bool:
    """
    Hook called before dashboard HTML is regenerated.

    Ensures ranked.json is up-to-date before dashboard reads it.

    Returns:
        True if rankings were updated
    """
    path = on_scraping_complete()
    return path is not None


def get_top_tweets(limit: int = 50) -> List[Dict[str, Any]]:
    """
    Get top ranked tweets for display.

    Args:
        limit: Maximum number of tweets

    Returns:
        List of top ranked tweets
    """
    if not is_ranking_enabled():
        return []

    try:
        import json
        from ranking.config import RCFG

        ranked_path = RCFG.get_output_path()
        if not ranked_path.exists():
            return []

        with open(ranked_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data.get("tweets", [])[:limit]

    except Exception as e:
        log.debug("Failed to load top tweets: %s", e)
        return []
