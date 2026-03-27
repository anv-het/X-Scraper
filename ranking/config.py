"""
ranking/config.py
=================
Configuration for the tweet ranking system.

All weights and settings are loaded from .env for easy tuning.
"""

from __future__ import annotations

import os
from pathlib import Path

# Import from parent config
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.settings import env, env_bool, env_float, env_int, ROOT_DIR


class RankingConfig:
    """Centralised ranking configuration."""

    # Master switch
    ENABLED: bool = env_bool("ENABLE_RANKING", False)

    # Score component weights (must sum to 1.0)
    WEIGHT_ACCOUNT: float = env_float("RANK_WEIGHT_ACCOUNT", 0.30)
    WEIGHT_RECENCY: float = env_float("RANK_WEIGHT_RECENCY", 0.25)
    WEIGHT_KEYWORD: float = env_float("RANK_WEIGHT_KEYWORD", 0.45)

    # Recency scoring
    RECENCY_HALF_LIFE_HOURS: float = env_float("RANK_RECENCY_HALF_LIFE", 6.0)
    RECENCY_MAX_AGE_HOURS: float = env_float("RANK_RECENCY_MAX_AGE", 168.0)  # 1 week

    # Account tier weights (0-100 scale)
    TIER_1_WEIGHT: int = env_int("RANK_TIER_1_WEIGHT", 100)
    TIER_2_WEIGHT: int = env_int("RANK_TIER_2_WEIGHT", 75)
    TIER_3_WEIGHT: int = env_int("RANK_TIER_3_WEIGHT", 50)

    # Custom account weights (JSON format: {"account": weight})
    CUSTOM_ACCOUNT_WEIGHTS: str = env("RANK_CUSTOM_ACCOUNT_WEIGHTS", "{}")

    # Relevance scoring strategy
    # keywords: keyword lexicon only (fastest)
    # embeddings: semantic similarity only
    # both: weighted blend of keywords + embeddings
    RELEVANCE_MODE: str = env("RANK_RELEVANCE_MODE", "keywords").strip().lower()

    # Backward compatibility for old switch; still honored when mode is not explicit
    USE_DENSE_EMBEDDINGS: bool = env_bool("RANK_USE_EMBEDDINGS", False)
    EMBEDDING_MODEL: str = env("RANK_EMBEDDING_MODEL", "all-MiniLM-L6-v2")
    EMBEDDING_THRESHOLD: float = env_float("RANK_EMBEDDING_THRESHOLD", 0.35)
    CONTENT_BLEND_KEYWORD: float = env_float("RANK_CONTENT_BLEND_KEYWORD", 0.60)
    CONTENT_BLEND_EMBEDDING: float = env_float("RANK_CONTENT_BLEND_EMBEDDING", 0.40)

    # Keyword boost multipliers (for high-impact terms)
    URGENT_KEYWORD_BOOST: float = env_float("RANK_URGENT_BOOST", 2.0)
    ENTITY_MENTION_BOOST: float = env_float("RANK_ENTITY_BOOST", 1.5)

    # Output
    RANKED_OUTPUT_FILE: str = env("RANK_OUTPUT_FILE", "ranked.json")
    TOP_N_TWEETS: int = env_int("RANK_TOP_N", 500)  # Max tweets in ranked.json

    @classmethod
    def get_output_path(cls) -> Path:
        """Return full path to ranked.json."""
        return ROOT_DIR / cls.RANKED_OUTPUT_FILE


RCFG = RankingConfig()
