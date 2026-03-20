"""
core/proxy_manager.py
=====================
Dynamic proxy pool with automatic rotation, ban detection, health
tracking, and seamless fallback to direct connection.

Features:
  - Loads proxies from .env (Bright Data auth + regular IP:PORT)
  - Parses both formats automatically:
        host:port:user:pass   →  http://user:pass@host:port
        ip:port               →  http://ip:port
  - Tracks per-proxy health: successes, failures, bans, latency
  - Auto-bans a proxy after N consecutive failures (configurable)
  - Auto-unbans proxies after a cooldown period (configurable)
  - Provides get_proxy() which returns the best available proxy or None
  - Global ON/OFF switch (PROXY_ENABLED in .env)
  - Scraping NEVER stops — if all proxies are banned → falls back to direct

Usage:
    from core.proxy_manager import ProxyManager

    pm = ProxyManager.from_env()       # reads .env
    proxy_url = pm.get_proxy()          # best proxy or None
    pm.report_success(proxy_url)        # mark success
    pm.report_failure(proxy_url)        # mark failure (auto-bans after threshold)
    pm.report_ban(proxy_url)            # immediate ban (e.g. HTTP 403)
"""

from __future__ import annotations

import logging
import os
import random
import time
from dataclasses import dataclass, field
from typing import Optional

log = logging.getLogger("xscraper")


# ── Proxy entry ───────────────────────────────────────────────────────────────

@dataclass
class ProxyEntry:
    """Runtime state for one proxy."""
    url: str                           # full URL:  http://user:pass@host:port
    label: str                         # human label: "BD-185.150.85.170" or "REG-1.2.3.4"
    proxy_type: str = "regular"        # "brightdata" or "regular"

    # Health tracking
    total_requests: int = 0
    total_successes: int = 0
    total_failures: int = 0
    consecutive_failures: int = 0
    total_bans: int = 0

    # Ban state
    is_banned: bool = False
    banned_at: float = 0.0
    ban_until: float = 0.0            # unix epoch — auto-unban after this

    # Latency (rolling average)
    avg_latency: float = 0.0
    last_used: float = 0.0
    last_success: float = 0.0

    def health_score(self) -> float:
        """Higher = healthier. Used to pick the best proxy."""
        if self.is_banned:
            return -1000.0
        score = 100.0
        # Penalise high failure rate
        if self.total_requests > 0:
            success_rate = self.total_successes / self.total_requests
            score += success_rate * 50
        # Penalise slow proxies
        if self.avg_latency > 5.0:
            score -= (self.avg_latency - 5.0) * 10
        # Penalise recently-used (spread load)
        age = time.time() - self.last_used
        if age < 3:
            score -= 30
        # Penalise ban history
        score -= self.total_bans * 20
        return score


# ── Proxy Manager ─────────────────────────────────────────────────────────────

class ProxyManager:
    """
    Smart proxy pool with auto-rotation, ban detection, and direct fallback.

    Scraping NEVER stops:
      - If a proxy fails → rotate to next
      - If all proxies banned → return None (caller uses direct connection)
      - Banned proxies auto-recover after BAN_COOLDOWN_SECONDS
    """

    def __init__(
        self,
        proxies: list[str],
        enabled: bool = True,
        ban_threshold: int = 3,
        ban_cooldown: int = 300,
        auto_fallback_direct: bool = True,
    ):
        """
        Args:
            proxies: List of proxy strings (either format - auto-detected)
            enabled: Master ON/OFF switch
            ban_threshold: Consecutive failures before auto-ban
            ban_cooldown: Seconds before a banned proxy is retried
            auto_fallback_direct: If True, return None when all proxies dead
                                  (so caller goes direct). If False, block.
        """
        self.enabled = enabled
        self.ban_threshold = ban_threshold
        self.ban_cooldown = ban_cooldown
        self.auto_fallback_direct = auto_fallback_direct

        self._proxies: list[ProxyEntry] = []
        self._round_robin_idx = 0

        for raw in proxies:
            entry = self._parse_proxy(raw)
            if entry:
                self._proxies.append(entry)

        if self._proxies:
            log.info(
                "[proxy-mgr] Loaded %d proxies (BD: %d, Regular: %d) | "
                "ban_threshold=%d, ban_cooldown=%ds",
                len(self._proxies),
                sum(1 for p in self._proxies if p.proxy_type == "brightdata"),
                sum(1 for p in self._proxies if p.proxy_type == "regular"),
                self.ban_threshold,
                self.ban_cooldown,
            )
        else:
            log.info("[proxy-mgr] No proxies loaded — all requests will be direct.")

    # ── Factory: from .env ────────────────────────────────────────────────

    @classmethod
    def from_env(cls) -> "ProxyManager":
        """Create a ProxyManager from environment variables."""
        enabled = os.environ.get("PROXY_ENABLED", "false").lower() in ("true", "1", "yes")
        proxy_str = os.environ.get("PROXIES", "")
        proxies = [p.strip() for p in proxy_str.split(",") if p.strip()]

        ban_threshold = int(os.environ.get("PROXY_BAN_THRESHOLD", "3"))
        ban_cooldown = int(os.environ.get("PROXY_BAN_COOLDOWN", "300"))
        auto_fallback = os.environ.get("PROXY_AUTO_FALLBACK_DIRECT", "true").lower() in ("true", "1", "yes")

        return cls(
            proxies=proxies,
            enabled=enabled,
            ban_threshold=ban_threshold,
            ban_cooldown=ban_cooldown,
            auto_fallback_direct=auto_fallback,
        )

    # ── Parsing ───────────────────────────────────────────────────────────

    @staticmethod
    def _parse_proxy(raw: str) -> Optional[ProxyEntry]:
        """
        Auto-detect proxy format and create a ProxyEntry.

        Supports:
          1. Already a URL: http://user:pass@host:port
          2. Bright Data:   host:port:user:pass   (4 parts with brd.superproxy.io)
          3. Regular:       ip:port               (2 parts)
        """
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            return None

        # Already a full URL
        if raw.startswith("http://") or raw.startswith("https://"):
            # Extract a label from the URL
            label = raw.split("@")[-1] if "@" in raw else raw.replace("http://", "")
            ptype = "brightdata" if "superproxy" in raw or "brd" in raw else "regular"
            return ProxyEntry(url=raw, label=label[:40], proxy_type=ptype)

        parts = raw.split(":")

        # Bright Data format: host:port:user:pass
        if len(parts) >= 4 and ("superproxy" in parts[0] or "brd" in parts[0]):
            host = parts[0]
            port = parts[1]
            user = parts[2]
            password = ":".join(parts[3:])  # password might contain ':'
            url = f"http://{user}:{password}@{host}:{port}"
            # Extract IP from username if present (e.g. -ip-1.2.3.4)
            ip_part = user.split("-ip-")[-1] if "-ip-" in user else host
            return ProxyEntry(
                url=url,
                label=f"BD-{ip_part}",
                proxy_type="brightdata",
            )

        # Regular format: ip:port
        if len(parts) == 2:
            ip, port = parts
            url = f"http://{ip}:{port}"
            return ProxyEntry(url=url, label=f"REG-{ip}", proxy_type="regular")

        # ip:port:user:pass (generic auth proxy)
        if len(parts) >= 4:
            host = parts[0]
            port = parts[1]
            user = parts[2]
            password = ":".join(parts[3:])
            url = f"http://{user}:{password}@{host}:{port}"
            return ProxyEntry(url=url, label=f"AUTH-{host}", proxy_type="regular")

        log.warning("[proxy-mgr] Cannot parse proxy: %s", raw)
        return None

    # ── Core: get best proxy ──────────────────────────────────────────────

    def get_proxy(self) -> Optional[str]:
        """
        Return the best available proxy URL, or None if:
          - Proxy system is disabled
          - All proxies are banned (and auto_fallback_direct=True)
          - No proxies loaded

        The caller should use None to mean "go direct (no proxy)".
        """
        if not self.enabled or not self._proxies:
            return None

        # First, check for auto-unban
        self._check_unbans()

        # Get all non-banned proxies
        available = [p for p in self._proxies if not p.is_banned]

        if not available:
            if self.auto_fallback_direct:
                log.warning(
                    "[proxy-mgr] ALL %d proxies banned — falling back to direct connection. "
                    "Next unban in %.0fs.",
                    len(self._proxies),
                    self._time_to_next_unban(),
                )
                return None
            else:
                # Wait for the soonest unban
                wait = self._time_to_next_unban()
                if wait > 0:
                    log.info("[proxy-mgr] Waiting %.0fs for proxy unban…", wait)
                    import asyncio
                    # Note: this blocks — only used if auto_fallback_direct=False
                    time.sleep(min(wait, 30))
                self._check_unbans()
                available = [p for p in self._proxies if not p.is_banned]
                if not available:
                    return None

        # Sort by health score (best first)
        available.sort(key=lambda p: p.health_score(), reverse=True)

        # Pick from top 3 with some randomness to spread load
        top_n = min(3, len(available))
        choice = random.choice(available[:top_n])
        choice.last_used = time.time()
        choice.total_requests += 1
        return choice.url

    def get_proxy_for_session(self, session_name: str) -> Optional[str]:
        """
        Get a proxy for a specific session. Uses consistent assignment
        so the same session tends to get the same proxy (for IP stickiness).
        Falls back to get_proxy() if the assigned proxy is banned.
        """
        if not self.enabled or not self._proxies:
            return None

        self._check_unbans()

        # Hash session name to get a consistent proxy index
        idx = hash(session_name) % len(self._proxies)
        assigned = self._proxies[idx]

        if not assigned.is_banned:
            assigned.last_used = time.time()
            assigned.total_requests += 1
            return assigned.url

        # Assigned proxy is banned — fall back to best available
        return self.get_proxy()

    # ── Reporting ─────────────────────────────────────────────────────────

    def report_success(self, proxy_url: str, latency: float = 0.0) -> None:
        """Mark a successful request through this proxy."""
        entry = self._find(proxy_url)
        if not entry:
            return
        entry.total_successes += 1
        entry.consecutive_failures = 0
        entry.last_success = time.time()
        if latency > 0:
            # Rolling average
            if entry.avg_latency == 0:
                entry.avg_latency = latency
            else:
                entry.avg_latency = entry.avg_latency * 0.7 + latency * 0.3

    def report_failure(self, proxy_url: str, reason: str = "") -> None:
        """
        Mark a failed request. Auto-bans after ban_threshold consecutive failures.
        """
        entry = self._find(proxy_url)
        if not entry:
            return
        entry.total_failures += 1
        entry.consecutive_failures += 1

        if entry.consecutive_failures >= self.ban_threshold:
            self._ban_proxy(entry, f"auto-ban after {entry.consecutive_failures} consecutive failures: {reason}")

    def report_ban(self, proxy_url: str, reason: str = "") -> None:
        """Immediately ban a proxy (e.g. got HTTP 403 from target site)."""
        entry = self._find(proxy_url)
        if not entry:
            return
        self._ban_proxy(entry, reason or "explicit ban")

    # ── Ban / Unban logic ─────────────────────────────────────────────────

    def _ban_proxy(self, entry: ProxyEntry, reason: str) -> None:
        """Ban a proxy with cooldown timer."""
        if entry.is_banned:
            return
        entry.is_banned = True
        entry.banned_at = time.time()
        entry.total_bans += 1

        # Exponential backoff: longer cooldown for repeat offenders
        cooldown = self.ban_cooldown * min(entry.total_bans, 5)
        entry.ban_until = time.time() + cooldown

        log.warning(
            "[proxy-mgr] BANNED %s for %ds — %s  (total bans: %d)",
            entry.label, cooldown, reason, entry.total_bans,
        )

    def _check_unbans(self) -> None:
        """Auto-unban proxies whose cooldown has expired."""
        now = time.time()
        for entry in self._proxies:
            if entry.is_banned and now >= entry.ban_until:
                entry.is_banned = False
                entry.consecutive_failures = 0
                log.info(
                    "[proxy-mgr] UNBANNED %s — giving it another chance (ban #%d)",
                    entry.label, entry.total_bans,
                )

    def _time_to_next_unban(self) -> float:
        """Seconds until the soonest banned proxy is unbanned."""
        banned = [p for p in self._proxies if p.is_banned]
        if not banned:
            return 0.0
        soonest = min(p.ban_until for p in banned)
        return max(0.0, soonest - time.time())

    # ── Lookup ────────────────────────────────────────────────────────────

    def _find(self, proxy_url: str) -> Optional[ProxyEntry]:
        """Find a ProxyEntry by URL."""
        for p in self._proxies:
            if p.url == proxy_url:
                return p
        return None

    # ── Info / Status ─────────────────────────────────────────────────────

    @property
    def total_count(self) -> int:
        return len(self._proxies)

    @property
    def available_count(self) -> int:
        self._check_unbans()
        return sum(1 for p in self._proxies if not p.is_banned)

    @property
    def banned_count(self) -> int:
        return sum(1 for p in self._proxies if p.is_banned)

    def enable(self) -> None:
        """Turn proxy system ON."""
        self.enabled = True
        log.info("[proxy-mgr] Proxy system ENABLED (%d proxies)", len(self._proxies))

    def disable(self) -> None:
        """Turn proxy system OFF — all requests go direct."""
        self.enabled = False
        log.info("[proxy-mgr] Proxy system DISABLED — all requests go direct")

    def unban_all(self) -> None:
        """Reset all bans (useful for manual intervention)."""
        for p in self._proxies:
            p.is_banned = False
            p.consecutive_failures = 0
        log.info("[proxy-mgr] All %d proxies UNBANNED", len(self._proxies))

    def status_summary(self) -> str:
        """Human-readable status of all proxies."""
        if not self._proxies:
            return "  (no proxies configured)"

        lines = [f"  Proxy system: {'ENABLED' if self.enabled else 'DISABLED'}"]
        lines.append(f"  Total: {len(self._proxies)} | Available: {self.available_count} | Banned: {self.banned_count}")
        lines.append("")

        for p in self._proxies:
            if p.is_banned:
                remaining = max(0, p.ban_until - time.time())
                status = f"BANNED (unban in {remaining:.0f}s, bans: {p.total_bans})"
            else:
                status = "ACTIVE"

            success_rate = (
                f"{p.total_successes}/{p.total_requests} ({p.total_successes/p.total_requests:.0%})"
                if p.total_requests > 0
                else "no requests yet"
            )
            lines.append(
                f"  {p.label:30s} {status:20s} | "
                f"reqs={success_rate} | "
                f"avg={p.avg_latency:.1f}s"
            )

        return "\n".join(lines)

    async def health_check(self, test_url: str = "https://httpbin.org/ip") -> tuple[int, int]:
        """
        Async health check: test all proxies against a URL.
        Returns (alive_count, dead_count).
        Marks dead proxies as banned.
        """
        import aiohttp

        alive, dead = 0, 0
        for entry in self._proxies:
            try:
                start = time.time()
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=10)
                ) as sess:
                    async with sess.get(test_url, proxy=entry.url) as resp:
                        latency = time.time() - start
                        if resp.status == 200:
                            alive += 1
                            entry.avg_latency = latency
                            log.info("  ✓ %s → OK (%.1fs)", entry.label, latency)
                        else:
                            dead += 1
                            self._ban_proxy(entry, f"health check HTTP {resp.status}")
                            log.warning("  ✗ %s → HTTP %d", entry.label, resp.status)
            except Exception as e:
                dead += 1
                self._ban_proxy(entry, f"health check: {type(e).__name__}")
                log.warning("  ✗ %s → %s", entry.label, type(e).__name__)

        return alive, dead
