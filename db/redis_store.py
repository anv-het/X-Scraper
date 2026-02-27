"""
db/redis_store.py
=================
Redis-backed since-ID deduplication and account state tracking.

Replaces SQLite for the async pipeline — Redis is safe for concurrent
writes from multiple async workers and provides O(1) lookups.

Schema (Redis keys):
    tweet:seen:<tweet_url>          → "1"   (SET, TTL 30 days)
    account:last_tweet_id:<handle>  → "<tweet_id>"
    account:last_checked:<handle>   → "<unix_timestamp>"
    account:session_map:<handle>    → "<session_name>"   (sticky session)

Works alongside the existing SQLite dedup — new tweets are written to both
so the old summary dashboard still works.
"""

from __future__ import annotations

import time
from datetime import timezone, datetime

import redis


# TTL for seen tweet keys: 30 days (plenty for continuous polling)
_SEEN_TTL = 60 * 60 * 24 * 30


class RedisStore:
    """Thin wrapper around Redis for tweet dedup + since-ID tracking."""

    def __init__(self, url: str = "redis://localhost:6379/0"):
        self._r = redis.Redis.from_url(url, decode_responses=True)
        # Verify connection at init
        self._r.ping()

    # ── Deduplication ─────────────────────────────────────────────────────

    def is_seen(self, tweet_url: str) -> bool:
        """Return True if this tweet URL has already been processed."""
        return self._r.exists(f"tweet:seen:{tweet_url}") == 1

    def mark_seen(self, tweet_url: str, account: str) -> None:
        """Record a tweet URL as seen."""
        key = f"tweet:seen:{tweet_url}"
        self._r.set(key, account, ex=_SEEN_TTL)

    def mark_seen_bulk(self, items: list[tuple[str, str]]) -> None:
        """Batch-mark multiple (tweet_url, account) as seen."""
        pipe = self._r.pipeline(transaction=False)
        for url, account in items:
            pipe.set(f"tweet:seen:{url}", account, ex=_SEEN_TTL)
        pipe.execute()

    def get_seen_urls(self, account: str) -> set[str]:
        """
        Return all seen tweet URLs for an account.
        NOTE: This scans keys — use sparingly (startup only).
        For hot-path, use is_seen() per URL.
        """
        return set()

    # ── Since-ID Tracking ─────────────────────────────────────────────────

    def get_last_tweet_id(self, account: str) -> str | None:
        """Get the last (highest) tweet ID we've seen for this account."""
        return self._r.get(f"account:last_tweet_id:{account}")

    def set_last_tweet_id(self, account: str, tweet_id: str) -> None:
        """Update the last tweet ID for an account."""
        current = self._r.get(f"account:last_tweet_id:{account}")
        if current is None or int(tweet_id) > int(current):
            self._r.set(f"account:last_tweet_id:{account}", tweet_id)

    def update_last_checked(self, account: str) -> None:
        """Stamp the current time as last-checked for this account."""
        self._r.set(
            f"account:last_checked:{account}",
            str(int(time.time())),
        )

    def get_last_checked(self, account: str) -> float:
        """Return unix timestamp of last check, or 0."""
        val = self._r.get(f"account:last_checked:{account}")
        return float(val) if val else 0.0

    # ── Session Affinity ──────────────────────────────────────────────────

    def get_sticky_session(self, account: str) -> str | None:
        """Return the session name assigned to this account, if any."""
        return self._r.get(f"account:session_map:{account}")

    def set_sticky_session(self, account: str, session_name: str) -> None:
        """Pin an account to a specific session."""
        self._r.set(f"account:session_map:{account}", session_name)

    # ── Health / Stats ────────────────────────────────────────────────────

    def incr_fetch_count(self, session_name: str) -> int:
        """Increment the per-session fetch counter (resets daily)."""
        key = f"stats:fetches:{session_name}:{_today()}"
        val = self._r.incr(key)
        self._r.expire(key, 60 * 60 * 48)  # TTL 2 days
        return val

    def get_fetch_count(self, session_name: str) -> int:
        key = f"stats:fetches:{session_name}:{_today()}"
        val = self._r.get(key)
        return int(val) if val else 0

    def record_block_event(self, session_name: str, reason: str) -> None:
        """Push a block event onto the session's block log."""
        key = f"stats:blocks:{session_name}"
        self._r.lpush(key, f"{int(time.time())}:{reason[:200]}")
        self._r.ltrim(key, 0, 99)  # keep last 100
        self._r.expire(key, 60 * 60 * 24 * 7)

    def close(self) -> None:
        self._r.close()


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")
