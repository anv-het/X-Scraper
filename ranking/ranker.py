"""
ranking/ranker.py
=================
Main ranking orchestrator.

Handles:
- Loading tweets from all account JSON files
- Scoring all tweets using TweetScorer
- Ranking and saving to ranked.json
- Incremental updates (only re-score new tweets)
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any

from ranking.config import RCFG
from ranking.scorer import TweetScorer

log = logging.getLogger("xscraper.ranking")

# IST timezone
IST = timezone(timedelta(hours=5, minutes=30))


class TweetRanker:
    """
    Orchestrates tweet ranking across all accounts.

    Usage:
        ranker = TweetRanker(output_dir="output")
        ranker.rank_all()
        # or
        ranker.rank_account("BBCWorld", tweets)
    """

    def __init__(self, output_dir: str = "output"):
        """
        Initialize the ranker.

        Args:
            output_dir: Directory containing per-account tweet JSON files
        """
        from config.settings import ROOT_DIR

        self.output_dir = ROOT_DIR / output_dir
        self.ranked_path = RCFG.get_output_path()
        self.scorer = TweetScorer()
        self._ranked_cache: Dict[str, float] = {}  # tweetUrl -> score
        self._load_existing_rankings()

    def _load_existing_rankings(self) -> None:
        """Load existing rankings from ranked.json for incremental updates."""
        if self.ranked_path.exists():
            try:
                with open(self.ranked_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    for tweet in data.get("tweets", []):
                        url = tweet.get("tweetUrl", "")
                        score = tweet.get("top_score", 0)
                        if url:
                            self._ranked_cache[url] = score
                log.debug("Loaded %d existing rankings", len(self._ranked_cache))
            except (json.JSONDecodeError, OSError) as e:
                log.warning("Could not load existing rankings: %s", e)

    def _load_account_tweets(self, account: str) -> List[Dict[str, Any]]:
        """Load tweets for a specific account."""
        json_path = self.output_dir / f"{account}_tweets.json"
        if not json_path.exists():
            return []

        try:
            with open(json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data.get("tweets", [])
        except (json.JSONDecodeError, OSError) as e:
            log.warning("Could not load tweets for %s: %s", account, e)
            return []

    def _get_all_accounts(self) -> List[str]:
        """Get list of all accounts with JSON files."""
        accounts = []
        for json_file in self.output_dir.glob("*_tweets.json"):
            account = json_file.stem.replace("_tweets", "")
            accounts.append(account)
        return accounts

    def score_tweet(
        self,
        tweet: Dict[str, Any],
        account: str
    ) -> Tuple[Dict[str, Any], float]:
        """
        Score a single tweet and add ranking fields.

        Returns:
            Tuple of (enriched_tweet, score)
        """
        score, breakdown = self.scorer.score_tweet(tweet, account)

        # Create enriched tweet with ranking fields
        enriched = dict(tweet)
        enriched["account"] = account
        enriched["top_score"] = score
        enriched["_score_breakdown"] = breakdown

        return enriched, score

    def rank_account_tweets(
        self,
        account: str,
        tweets: Optional[List[Dict[str, Any]]] = None,
        force_rescore: bool = False
    ) -> List[Tuple[Dict[str, Any], float]]:
        """
        Rank tweets for a single account.

        Args:
            account: Account handle
            tweets: Optional list of tweets (loaded from file if not provided)
            force_rescore: If True, rescore even if cached

        Returns:
            List of (enriched_tweet, score) tuples, sorted by score descending
        """
        if tweets is None:
            tweets = self._load_account_tweets(account)

        if not tweets:
            return []

        results = []
        new_count = 0

        for tweet in tweets:
            url = tweet.get("tweetUrl", "")

            # Check cache for existing score
            if not force_rescore and url in self._ranked_cache:
                enriched = dict(tweet)
                enriched["account"] = account
                enriched["top_score"] = self._ranked_cache[url]
                results.append((enriched, self._ranked_cache[url]))
            else:
                # Score the tweet
                enriched, score = self.score_tweet(tweet, account)
                results.append((enriched, score))
                if url:
                    self._ranked_cache[url] = score
                new_count += 1

        if new_count > 0:
            log.debug("Scored %d new tweets for @%s", new_count, account)

        # Sort by score descending
        results.sort(key=lambda x: x[1], reverse=True)
        return results

    def rank_all(self, force_rescore: bool = False) -> List[Dict[str, Any]]:
        """
        Rank all tweets from all accounts.

        Args:
            force_rescore: If True, rescore all tweets regardless of cache

        Returns:
            List of ranked tweets (enriched with account, top_score, top_rank)
        """
        start_time = time.time()
        accounts = self._get_all_accounts()

        if not accounts:
            log.warning("No account JSON files found in %s", self.output_dir)
            return []

        log.info("Ranking tweets from %d accounts...", len(accounts))

        all_scored: List[Tuple[Dict[str, Any], float]] = []

        for account in accounts:
            scored = self.rank_account_tweets(account, force_rescore=force_rescore)
            all_scored.extend(scored)

        # Sort all tweets by score
        all_scored.sort(key=lambda x: x[1], reverse=True)

        # Add rank and limit to top N
        ranked_tweets = []
        for rank, (tweet, score) in enumerate(all_scored[:RCFG.TOP_N_TWEETS], start=1):
            tweet["top_rank"] = rank
            # Remove internal breakdown from output (keep it lightweight)
            tweet.pop("_score_breakdown", None)
            ranked_tweets.append(tweet)

        elapsed = time.time() - start_time
        log.debug(
            "Ranked %d tweets (top %d) in %.2fs",
            len(all_scored), len(ranked_tweets), elapsed
        )

        return ranked_tweets

    def save_rankings(self, tweets: Optional[List[Dict[str, Any]]] = None) -> Path:
        """
        Save ranked tweets to ranked.json.

        Args:
            tweets: Pre-ranked tweets (will rank_all() if not provided)

        Returns:
            Path to saved file
        """
        if tweets is None:
            tweets = self.rank_all()

        now_ist = datetime.now(IST).strftime("%d-%b-%Y %I:%M:%S %p IST")

        payload = {
            "updated_at": now_ist,
            "total_tweets": len(tweets),
            "top_n": RCFG.TOP_N_TWEETS,
            "scoring_weights": {
                "account": RCFG.WEIGHT_ACCOUNT,
                "recency": RCFG.WEIGHT_RECENCY,
                "keyword": RCFG.WEIGHT_KEYWORD
            },
            "relevance": {
                "mode": self.scorer._relevance_mode,
                "blend": {
                    "keyword": round(self.scorer._content_keyword_weight, 4),
                    "embedding": round(self.scorer._content_embedding_weight, 4),
                } if self.scorer._relevance_mode == "both" else None,
            },
            "tweets": tweets
        }

        # Atomic write
        self.ranked_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.ranked_path.with_suffix(".tmp")

        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

        tmp_path.replace(self.ranked_path)

        # Show top score for visibility
        top_score = tweets[0].get("top_score", 0) if tweets else 0
        log.info("[RANKING] Updated ranked.json → %d tweets (top: %.1f)", len(tweets), top_score)

        return self.ranked_path

    def update_with_new_tweets(
        self,
        account: str,
        new_tweets: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        Incrementally update rankings with newly fetched tweets.

        This is called after scraping to immediately score new tweets
        without re-ranking the entire corpus.

        Args:
            account: Account handle
            new_tweets: List of newly fetched tweets

        Returns:
            List of scored new tweets
        """
        if not new_tweets or not RCFG.ENABLED:
            return []

        scored_new = []
        for tweet in new_tweets:
            enriched, score = self.score_tweet(tweet, account)
            url = tweet.get("tweetUrl", "")
            if url:
                self._ranked_cache[url] = score
            scored_new.append(enriched)

        log.debug(
            "Scored %d new tweets for @%s (avg score: %.1f)",
            len(scored_new),
            account,
            sum(t["top_score"] for t in scored_new) / len(scored_new) if scored_new else 0
        )

        return scored_new


# ──────────────────────────────────────────────────────────────────────────────
# Convenience functions
# ──────────────────────────────────────────────────────────────────────────────

_global_ranker: Optional[TweetRanker] = None


def get_ranker(output_dir: str = "output") -> TweetRanker:
    """Get or create the global ranker instance."""
    global _global_ranker
    if _global_ranker is None:
        _global_ranker = TweetRanker(output_dir)
    return _global_ranker


def rank_and_save(force_rescore: bool = False) -> Path:
    """Convenience function to rank all tweets and save."""
    ranker = get_ranker()
    tweets = ranker.rank_all(force_rescore=force_rescore)
    return ranker.save_rankings(tweets)


def score_new_tweets(account: str, tweets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Score newly fetched tweets (called from scraper)."""
    if not RCFG.ENABLED:
        return tweets
    ranker = get_ranker()
    return ranker.update_with_new_tweets(account, tweets)


# ──────────────────────────────────────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    import argparse

    # Setup logging
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S"
    )

    parser = argparse.ArgumentParser(description="Rank all scraped tweets")
    parser.add_argument(
        "--force", "-f",
        action="store_true",
        help="Force re-score all tweets (ignore cache)"
    )
    parser.add_argument(
        "--output-dir", "-o",
        default="output",
        help="Directory containing tweet JSON files"
    )
    args = parser.parse_args()

    # Override config
    if not RCFG.ENABLED:
        log.warning("Ranking is disabled in config. Running anyway for CLI...")

    ranker = TweetRanker(output_dir=args.output_dir)
    path = ranker.save_rankings(ranker.rank_all(force_rescore=args.force))
    print(f"\nRanked tweets saved to: {path}")
