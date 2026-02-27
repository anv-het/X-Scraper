"""
core/session_pool.py
====================
Multi-session pool with health tracking, automatic rotation, and
per-session rate-limit state.

Each "session" is one authenticated X account with its own cookies,
auth_token, csrf token, and optionally a paired proxy.

The pool:
  - Picks the healthiest session for each request
  - Pauses sessions that get 429'd or soft-blocked
  - Tracks per-session rate-limit windows (x-rate-limit-remaining / reset)
  - Supports sticky session affinity (account→session mapping via Redis)
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

log = logging.getLogger("xscraper")


@dataclass
class SessionState:
    """Runtime state for one authenticated X session."""
    name: str                          # human label, e.g. "session_1"
    bearer: str = ""
    csrf: str = ""
    auth_token: str = ""
    cookies: dict = field(default_factory=dict)
    query_ids: dict = field(default_factory=dict)
    proxy: str | None = None           # paired proxy URL (or None = direct)

    # Rate-limit tracking
    rate_remaining: int = 999
    rate_reset_at: float = 0.0         # unix epoch

    # Health
    is_paused: bool = False
    pause_until: float = 0.0           # unix epoch — resume after this
    consecutive_empty: int = 0         # soft-block detector
    consecutive_429: int = 0
    total_requests: int = 0
    total_errors: int = 0
    last_used: float = 0.0

    def cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items())

    def headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.bearer}",
            "x-csrf-token": self.csrf,
            "x-twitter-auth-type": "OAuth2Session",
            "x-twitter-client-language": "en",
            "x-twitter-active-user": "yes",
            "Content-Type": "application/json",
            "Cookie": self.cookie_header(),
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Referer": "https://x.com/",
            "Origin": "https://x.com",
        }

    def is_available(self) -> bool:
        """Return True if this session can take requests right now."""
        if self.is_paused and time.time() < self.pause_until:
            return False
        if self.is_paused and time.time() >= self.pause_until:
            # Auto-unpause
            self.is_paused = False
            self.consecutive_429 = 0
            self.consecutive_empty = 0
            log.info("[pool] Session '%s' resumed after pause.", self.name)
        return not self.is_paused

    def pause(self, seconds: float, reason: str = "") -> None:
        self.is_paused = True
        self.pause_until = time.time() + seconds
        log.warning(
            "[pool] Session '%s' PAUSED for %.0fs — %s",
            self.name, seconds, reason,
        )

    def update_rate_headers(self, headers: dict) -> None:
        """Parse rate-limit headers from a response."""
        try:
            remaining = headers.get("x-rate-limit-remaining")
            reset = headers.get("x-rate-limit-reset")
            if remaining is not None:
                self.rate_remaining = int(remaining)
            if reset is not None:
                self.rate_reset_at = float(reset)
        except (ValueError, TypeError):
            pass

    def time_until_rate_reset(self) -> float:
        """Seconds until the rate-limit window resets (0 if already past)."""
        return max(0.0, self.rate_reset_at - time.time())

    def health_score(self) -> float:
        """
        Higher = healthier. Used to pick the best session.
        Factors: rate_remaining, recency, error rate.
        """
        score = float(self.rate_remaining)
        # Penalise recently-used sessions (spread load)
        age = time.time() - self.last_used
        if age < 5:
            score -= 50
        # Penalise error-prone sessions
        if self.total_requests > 0:
            error_rate = self.total_errors / self.total_requests
            score -= error_rate * 100
        return score


class SessionPool:
    """
    Manages multiple X auth sessions and provides the best one for each
    request.  Thread/asyncio-safe via an asyncio.Lock.
    """

    def __init__(self):
        self._sessions: list[SessionState] = []
        self._lock = asyncio.Lock()
        self._round_robin_idx = 0

    # ── Loading ───────────────────────────────────────────────────────────

    def load_from_directory(self, sessions_dir: Path, proxies: list[str] | None = None) -> int:
        """
        Load all session_*.json files from a directory.
        Each file should have the same schema as the existing session.json.
        Proxies are paired in round-robin: session_1 → proxy_1, etc.
        Returns the number of sessions loaded.
        """
        files = sorted(sessions_dir.glob("session_*.json"))
        if not files:
            # Fall back to the single session.json
            single = sessions_dir / "session.json"
            if single.exists():
                files = [single]

        proxy_list = list(proxies or [])
        for idx, fpath in enumerate(files):
            try:
                with open(fpath, encoding="utf-8") as fh:
                    data = json.load(fh)
                # Assign proxies in round-robin to spread across sessions
                proxy = proxy_list[idx % len(proxy_list)] if proxy_list else None
                sess = SessionState(
                    name=fpath.stem,
                    bearer=data.get("bearer", ""),
                    csrf=data.get("csrf", ""),
                    auth_token=data.get("auth_token", ""),
                    cookies=data.get("cookies", {}),
                    query_ids=data.get("query_ids", {}),
                    proxy=proxy,
                )
                if sess.auth_token and sess.csrf:
                    self._sessions.append(sess)
                    log.info(
                        "[pool] Loaded session '%s' (proxy: %s)",
                        sess.name, sess.proxy or "direct",
                    )
                else:
                    log.warning("[pool] Skipping '%s' — missing auth_token or csrf.", fpath.name)
            except Exception as e:
                log.error("[pool] Failed to load '%s': %s", fpath, e)

        return len(self._sessions)

    def load_single_session(self, session_path: Path, proxy: str | None = None) -> bool:
        """Load the existing single session.json (backward compat)."""
        if not session_path.exists():
            return False
        try:
            with open(session_path, encoding="utf-8") as fh:
                data = json.load(fh)
            sess = SessionState(
                name="primary",
                bearer=data.get("bearer", ""),
                csrf=data.get("csrf", ""),
                auth_token=data.get("auth_token", ""),
                cookies=data.get("cookies", {}),
                query_ids=data.get("query_ids", {}),
                proxy=proxy,
            )
            if sess.auth_token and sess.csrf:
                self._sessions.append(sess)
                log.info("[pool] Loaded primary session (proxy: %s)", proxy or "direct")
                return True
        except Exception as e:
            log.error("[pool] Failed to load session: %s", e)
        return False

    # ── Selection ─────────────────────────────────────────────────────────

    def soonest_resume(self) -> float:
        """Seconds until the earliest paused session resumes (0 if one is ready)."""
        available = [s for s in self._sessions if s.is_available()]
        if available:
            return 0.0
        soonest = min(
            (s.pause_until for s in self._sessions if s.is_paused),
            default=0,
        )
        return max(0.0, soonest - time.time()) if soonest else 0.0

    async def get_session(self, preferred_name: str | None = None) -> SessionState | None:
        """
        Pick the best available session.
        If preferred_name is set (sticky affinity), try that first.
        Falls back to healthiest available session.

        Returns None immediately if all sessions are paused — the caller
        (tier runner) should decide whether to sleep or skip.
        """
        async with self._lock:
            available = [s for s in self._sessions if s.is_available()]

            if not available:
                # DON'T sleep here — return None so the caller isn't blocked
                return None

            if preferred_name:
                for s in available:
                    if s.name == preferred_name:
                        s.last_used = time.time()
                        s.total_requests += 1
                        return s

            available.sort(key=lambda s: s.health_score(), reverse=True)
            best = available[0]
            best.last_used = time.time()
            best.total_requests += 1
            return best

    async def report_success(self, session: SessionState) -> None:
        async with self._lock:
            session.consecutive_empty = 0
            session.consecutive_429 = 0

    async def report_empty(self, session: SessionState, account: str) -> None:
        async with self._lock:
            session.consecutive_empty += 1
            if session.consecutive_empty >= 5:
                session.pause(
                    random.uniform(120, 300),
                    f"Soft-block suspected: {session.consecutive_empty} empty responses for @{account}",
                )

    async def report_rate_limit(self, session: SessionState, wait_seconds: float) -> None:
        async with self._lock:
            session.consecutive_429 += 1
            session.total_errors += 1
            pause_time = max(wait_seconds, 60) + random.uniform(5, 15)
            session.pause(pause_time, f"HTTP 429 (attempt #{session.consecutive_429})")

    async def report_error(self, session: SessionState, error: str) -> None:
        async with self._lock:
            session.total_errors += 1
            if session.total_errors > 10 and session.total_requests > 0:
                error_rate = session.total_errors / session.total_requests
                if error_rate > 0.5:
                    session.pause(
                        random.uniform(300, 600),
                        f"High error rate ({error_rate:.0%}): {error}",
                    )

    # ── Info ──────────────────────────────────────────────────────────────

    @property
    def session_count(self) -> int:
        return len(self._sessions)

    @property
    def available_count(self) -> int:
        return sum(1 for s in self._sessions if s.is_available())

    def status_summary(self) -> str:
        lines = []
        for s in self._sessions:
            status = "ACTIVE" if s.is_available() else f"PAUSED (resumes in {s.time_until_rate_reset():.0f}s)"
            lines.append(
                f"  {s.name}: {status} | "
                f"rate_remaining={s.rate_remaining} | "
                f"reqs={s.total_requests} errs={s.total_errors} | "
                f"proxy={s.proxy or 'direct'}"
            )
        return "\n".join(lines)

    def get_query_id(self, operation: str) -> str:
        """Get a query ID from any loaded session (they should all match)."""
        for s in self._sessions:
            qid = s.query_ids.get(operation)
            if qid:
                return qid
        defaults = {
            "UserTweets": "V7H0Ur3kEJjE4xTo3BRndQ",
            "UserByScreenName": "qW5u-DAuXpMEG0zaGVs28g",
        }
        return defaults.get(operation, "")
