"""
ranking/scorer.py
=================
Core tweet scoring engine.

Combines three scoring components:
1. Account importance (configurable tier-based weights)
2. Recency (exponential time-decay)
3. Content relevance (keyword matching + optional embeddings)

Formula:
    total_score = (account × W_a) + (recency × W_r) + (keyword × W_k)

All scores are normalized to 0-100 scale.
"""

from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Tuple, Any

from ranking.config import RCFG
from ranking.keywords import calculate_keyword_score

log = logging.getLogger("xscraper.ranking")

# IST timezone
IST = timezone(timedelta(hours=5, minutes=30))


class TweetScorer:
    """
    Scores tweets based on account importance, recency, and content.

    Usage:
        scorer = TweetScorer()
        score, breakdown = scorer.score_tweet(tweet_dict, account_name)
    """

    def __init__(self):
        self._account_weights: Dict[str, int] = {}
        self._tier1_accounts: set = set()
        self._tier2_accounts: set = set()
        self._embeddings_enabled = False
        self._relevance_mode = "keywords"
        self._content_keyword_weight = 1.0
        self._content_embedding_weight = 0.0
        self._use_dynamic_weights = True  # Use follower/badge based weights
        self._load_config()

    def _load_config(self) -> None:
        """Load account weights and tier configuration."""
        import os

        # Load tier accounts from env
        tier1 = os.environ.get("TIER_1_HIGH", "")
        tier2 = os.environ.get("TIER_2_MEDIUM", "")

        self._tier1_accounts = {
            a.strip().lower() for a in tier1.split(",") if a.strip()
        }
        self._tier2_accounts = {
            a.strip().lower() for a in tier2.split(",") if a.strip()
        }

        # Load custom weights
        try:
            custom = json.loads(RCFG.CUSTOM_ACCOUNT_WEIGHTS)
            self._account_weights = {
                k.lower(): int(v) for k, v in custom.items()
            }
        except (json.JSONDecodeError, ValueError):
            self._account_weights = {}

        valid_modes = {"keywords", "embeddings", "both"}
        raw_mode = os.environ.get("RANK_RELEVANCE_MODE", "").strip().lower()
        mode = raw_mode if raw_mode in valid_modes else ""

        # Backward compatibility: when mode is invalid/missing, infer from old boolean switch
        if not mode:
            mode = "both" if RCFG.USE_DENSE_EMBEDDINGS else "keywords"
            if raw_mode and raw_mode not in valid_modes:
                log.warning(
                    "Invalid RANK_RELEVANCE_MODE=%s. Falling back to %s.",
                    raw_mode,
                    mode,
                )

        self._relevance_mode = mode

        # Normalize blend weights once at startup
        kw_w = max(0.0, float(RCFG.CONTENT_BLEND_KEYWORD))
        emb_w = max(0.0, float(RCFG.CONTENT_BLEND_EMBEDDING))
        total_w = kw_w + emb_w
        if total_w <= 0:
            kw_w, emb_w = 0.6, 0.4
            total_w = 1.0
        self._content_keyword_weight = kw_w / total_w
        self._content_embedding_weight = emb_w / total_w

        need_embeddings = self._relevance_mode in {"embeddings", "both"}
        if need_embeddings:
            from ranking import embeddings
            if embeddings.load_model(RCFG.EMBEDDING_MODEL):
                self._embeddings_enabled = True
                log.info("Dense embeddings enabled for scoring (mode=%s)", self._relevance_mode)
            else:
                log.warning(
                    "Embeddings requested (mode=%s) but model is unavailable. "
                    "Falling back to keyword scoring.",
                    self._relevance_mode,
                )
                self._relevance_mode = "keywords"

    def _compute_content_score(self, keyword_score: float, embedding_score: float) -> float:
        """Compute content relevance score based on configured mode."""
        if self._relevance_mode == "embeddings":
            return embedding_score

        if self._relevance_mode == "both":
            return (
                keyword_score * self._content_keyword_weight +
                embedding_score * self._content_embedding_weight
            )

        # Default mode: keywords
        return keyword_score

    def get_account_weight(self, account: str) -> Tuple[int, Dict[str, Any]]:
        """
        Get the importance weight for an account.

        Returns:
            Tuple of (weight 0-100, metadata dict with followers/badge info)
        """
        account_lower = account.lower()

        # Check custom weights first (override everything)
        if account_lower in self._account_weights:
            return self._account_weights[account_lower], {"source": "custom"}

        # Try dynamic weight from cached metadata (followers + badges)
        if self._use_dynamic_weights:
            try:
                from ranking.account_metadata import get_account_weight, get_account_info
                weight = get_account_weight(account)
                info = get_account_info(account)
                if info.get("cached"):
                    return weight, {
                        "source": "metadata",
                        "followers": info.get("followers", 0),
                        "badge": info.get("badge", "none"),
                    }
            except Exception:
                pass

        # Fallback to tier-based weights
        if account_lower in self._tier1_accounts:
            return RCFG.TIER_1_WEIGHT, {"source": "tier1"}

        if account_lower in self._tier2_accounts:
            return RCFG.TIER_2_WEIGHT, {"source": "tier2"}

        return RCFG.TIER_3_WEIGHT, {"source": "tier3"}

    def calculate_recency_score(
        self,
        tweet_date: str,
        tweet_time: str,
        reference_time: Optional[datetime] = None
    ) -> float:
        """
        Calculate recency score using exponential decay.

        Formula: score = 100 * 2^(-age_hours / half_life)

        Args:
            tweet_date: Date string "DD-Mon-YYYY"
            tweet_time: Time string "HH:MM:SS AM/PM IST"
            reference_time: Reference time (default: now)

        Returns:
            Score 0-100, where 100 = just posted, decays over time
        """
        if reference_time is None:
            reference_time = datetime.now(IST)

        try:
            # Parse tweet timestamp
            clean_time = tweet_time.replace(" IST", "") if tweet_time else "12:00:00 PM"
            dt_str = f"{tweet_date} {clean_time}".strip()
            tweet_dt = datetime.strptime(dt_str, "%d-%b-%Y %I:%M:%S %p")
            tweet_dt = tweet_dt.replace(tzinfo=IST)

            # Calculate age in hours
            age_seconds = (reference_time - tweet_dt).total_seconds()
            age_hours = max(0, age_seconds / 3600)

            # Cap at max age
            if age_hours > RCFG.RECENCY_MAX_AGE_HOURS:
                return 0.0

            # Exponential decay
            half_life = RCFG.RECENCY_HALF_LIFE_HOURS
            score = 100.0 * math.pow(2, -age_hours / half_life)

            return max(0.0, min(100.0, score))

        except (ValueError, TypeError) as e:
            log.debug("Failed to parse tweet time: %s %s - %s", tweet_date, tweet_time, e)
            return 50.0  # Default middle score

    def calculate_keyword_score(self, text: str) -> Tuple[float, List[str], Dict[str, int]]:
        """
        Calculate content relevance score based on keywords.

        Returns:
            Tuple of (score 0-100, matched_keywords, category_counts)
        """
        return calculate_keyword_score(text)

    def calculate_embedding_score(self, text: str) -> Tuple[float, int]:
        """
        Calculate semantic similarity score using embeddings.

        Returns:
            Tuple of (score 0-100, best_reference_index)
        """
        if not self._embeddings_enabled:
            return 0.0, -1

        from ranking import embeddings
        similarity, ref_idx = embeddings.compute_similarity(text)

        # Scale similarity (typically 0.2-0.7 range) to 0-100
        # Threshold below which we consider it not relevant
        if similarity < RCFG.EMBEDDING_THRESHOLD:
            return 0.0, ref_idx

        # Scale: threshold->1.0 maps to 0->100
        scaled = ((similarity - RCFG.EMBEDDING_THRESHOLD) /
                  (1.0 - RCFG.EMBEDDING_THRESHOLD)) * 100

        return min(100.0, max(0.0, scaled)), ref_idx

    def score_tweet(
        self,
        tweet: Dict[str, Any],
        account: str,
        reference_time: Optional[datetime] = None
    ) -> Tuple[float, Dict[str, Any]]:
        """
        Calculate the total score for a tweet.

        Args:
            tweet: Tweet dictionary with text, date, time fields
            account: Account handle that posted the tweet
            reference_time: Reference time for recency calculation

        Returns:
            Tuple of (total_score, breakdown_dict)
        """
        text = tweet.get("text", "")
        date = tweet.get("date", "")
        time = tweet.get("time", "")

        # Calculate component scores
        account_score, account_meta = self.get_account_weight(account)
        recency_score = self.calculate_recency_score(date, time, reference_time)
        keyword_score = 0.0
        keywords: List[str] = []
        categories: Dict[str, int] = {}
        if self._relevance_mode in {"keywords", "both"}:
            keyword_score, keywords, categories = self.calculate_keyword_score(text)

        # Optional embedding score
        embedding_score = 0.0
        best_ref_idx = -1
        if self._relevance_mode in {"embeddings", "both"} and self._embeddings_enabled and text:
            embedding_score, best_ref_idx = self.calculate_embedding_score(text)

        content_score = self._compute_content_score(keyword_score, embedding_score)

        # Calculate weighted total
        total = (
            account_score * RCFG.WEIGHT_ACCOUNT +
            recency_score * RCFG.WEIGHT_RECENCY +
            content_score * RCFG.WEIGHT_KEYWORD
        )

        # Build breakdown
        breakdown = {
            "account_score": round(account_score, 2),
            "account_meta": account_meta,
            "recency_score": round(recency_score, 2),
            "keyword_score": round(keyword_score, 2),
            "content_score": round(content_score, 2),
            "embedding_score": round(embedding_score, 2) if self._embeddings_enabled else None,
            "embedding_reference_index": best_ref_idx if best_ref_idx >= 0 else None,
            "relevance_mode": self._relevance_mode,
            "content_mix": {
                "keyword": round(self._content_keyword_weight, 4),
                "embedding": round(self._content_embedding_weight, 4),
            } if self._relevance_mode == "both" else None,
            "keywords_matched": keywords[:10],  # Top 10
            "keyword_categories": categories,
            "weights": {
                "account": RCFG.WEIGHT_ACCOUNT,
                "recency": RCFG.WEIGHT_RECENCY,
                "keyword": RCFG.WEIGHT_KEYWORD
            }
        }

        return round(total, 2), breakdown

    def score_tweets_batch(
        self,
        tweets: List[Dict[str, Any]],
        account: str,
        reference_time: Optional[datetime] = None
    ) -> List[Tuple[float, Dict[str, Any]]]:
        """
        Score multiple tweets efficiently.

        If embeddings are enabled, uses batch processing for better performance.
        """
        if not tweets:
            return []

        results = []

        # If embeddings enabled, batch process them first
        if self._embeddings_enabled:
            from ranking import embeddings
            texts = [t.get("text", "") for t in tweets]
            embedding_results = embeddings.compute_batch_similarity(texts)
        else:
            embedding_results = [(0.0, -1)] * len(tweets)

        # Score each tweet
        for i, tweet in enumerate(tweets):
            text = tweet.get("text", "")
            date = tweet.get("date", "")
            time = tweet.get("time", "")

            # Component scores
            account_score, _account_meta = self.get_account_weight(account)
            recency_score = self.calculate_recency_score(date, time, reference_time)

            keyword_score = 0.0
            keywords = []
            categories = {}
            if self._relevance_mode in {"keywords", "both"}:
                keyword_score, keywords, categories = self.calculate_keyword_score(text)

            # Embedding score from batch
            embedding_score, best_ref_idx = embedding_results[i]
            if self._embeddings_enabled and embedding_score > 0:
                # Scale it
                if embedding_score >= RCFG.EMBEDDING_THRESHOLD:
                    embedding_score = ((embedding_score - RCFG.EMBEDDING_THRESHOLD) /
                                       (1.0 - RCFG.EMBEDDING_THRESHOLD)) * 100
                else:
                    embedding_score = 0.0

            # Content score
            if self._relevance_mode not in {"embeddings", "both"}:
                embedding_score = 0.0

            content_score = self._compute_content_score(keyword_score, embedding_score)

            # Total
            total = (
                account_score * RCFG.WEIGHT_ACCOUNT +
                recency_score * RCFG.WEIGHT_RECENCY +
                content_score * RCFG.WEIGHT_KEYWORD
            )

            breakdown = {
                "account_score": round(account_score, 2),
                "recency_score": round(recency_score, 2),
                "keyword_score": round(keyword_score, 2),
                "content_score": round(content_score, 2),
                "embedding_score": round(embedding_score, 2) if self._embeddings_enabled else None,
                "relevance_mode": self._relevance_mode,
                "keywords_matched": keywords[:10],
                "keyword_categories": categories
            }

            results.append((round(total, 2), breakdown))

        return results
