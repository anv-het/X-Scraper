"""
core/scheduler.py
=================
Priority-tier classification and account grouping for the async scraper.

Tier assignments are read from the .env file:
    TIER_1_HIGH=POTUS,realDonaldTrump,VP,Reuters,BBCWorld,...
    TIER_2_MEDIUM=jpmorgan,GoldmanSachs,...

Anything not in Tier 1 or 2 automatically falls into Tier 3 (LOW).

Override intervals:
    TIER_1_INTERVAL=10,15
    TIER_2_INTERVAL=20,30
    TIER_3_INTERVAL=45,60
"""

from __future__ import annotations

import os
import logging

log = logging.getLogger("xscraper")


# ── Read tier lists from .env (comma-separated handles) ──────────────────────

def _parse_csv_env(key: str) -> set[str]:
    """Read a comma-separated env var and return a set of stripped handles."""
    raw = os.environ.get(key, "")
    return {h.strip().lstrip("@") for h in raw.split(",") if h.strip()}


def _parse_interval_env(key: str, default: tuple[int, int]) -> tuple[int, int]:
    """Read 'min,max' from env and return as tuple."""
    raw = os.environ.get(key, "")
    if raw:
        parts = [p.strip() for p in raw.split(",")]
        if len(parts) == 2:
            try:
                return (int(parts[0]), int(parts[1]))
            except ValueError:
                pass
    return default


# ── Defaults (used when .env keys are missing) ───────────────────────────────

# Tier 1 — Government decision-makers (heads of state, cabinet, intelligence)
_DEFAULT_TIER_1: set[str] = {
    "POTUS", "VP", "realDonaldTrump",
    "SecRubio", "PeteHegseth", "AGPamBondi",
    "SecScottBessent", "howardlutnick",
    "DNIGabbard", "TulsiGabbard",
    "CIADirector", "DCIARatcliffe",
    "SecWar",
}

# Tier 2 — Major news wires + financial institutions
_DEFAULT_TIER_2: set[str] = {
    "Reuters", "BBCWorld", "BBCNews", "BBCBreaking",
    "Channel4News", "ABC",
    "ReutersPolitics", "ReutersAsia",
    "bpolitics", "business", "markets", "economics",
    "jpmorgan", "GoldmanSachs", "BlackRock", "BankofAmerica",
}


def _load_tier_accounts() -> tuple[set[str], set[str]]:
    """Load tier 1 and tier 2 account sets (from .env or defaults)."""
    t1 = _parse_csv_env("TIER_1_HIGH")
    t2 = _parse_csv_env("TIER_2_MEDIUM")
    if not t1:
        t1 = _DEFAULT_TIER_1
        log.debug("[scheduler] TIER_1_HIGH not in .env — using built-in defaults")
    if not t2:
        t2 = _DEFAULT_TIER_2
        log.debug("[scheduler] TIER_2_MEDIUM not in .env — using built-in defaults")
    return t1, t2


# ── Initialise at import time ─────────────────────────────────────────────────

TIER_1_ACCOUNTS, TIER_2_ACCOUNTS = _load_tier_accounts()

TIER_INTERVALS: dict[int, tuple[int, int]] = {
    1: _parse_interval_env("TIER_1_INTERVAL", (10, 15)),
    2: _parse_interval_env("TIER_2_INTERVAL", (20, 30)),
    3: _parse_interval_env("TIER_3_INTERVAL", (45, 60)),
}

TIER_LABELS: dict[int, str] = {
    1: "HIGH",
    2: "MEDIUM",
    3: "LOW",
}


# ── Classification helpers ────────────────────────────────────────────────────

def classify_tier(account: str) -> int:
    """Return the priority tier (1, 2, or 3) for an account handle."""
    if account in TIER_1_ACCOUNTS:
        return 1
    if account in TIER_2_ACCOUNTS:
        return 2
    return 3


def group_by_tier(accounts: list[str]) -> dict[int, list[str]]:
    """Split a list of account handles into tier buckets."""
    tiers: dict[int, list[str]] = {1: [], 2: [], 3: []}
    for acc in accounts:
        tiers[classify_tier(acc)].append(acc)
    return tiers


def reload_tiers() -> None:
    """Re-read tier assignments from env (call after .env reload)."""
    global TIER_1_ACCOUNTS, TIER_2_ACCOUNTS
    TIER_1_ACCOUNTS, TIER_2_ACCOUNTS = _load_tier_accounts()
    TIER_INTERVALS[1] = _parse_interval_env("TIER_1_INTERVAL", (10, 15))
    TIER_INTERVALS[2] = _parse_interval_env("TIER_2_INTERVAL", (20, 30))
    TIER_INTERVALS[3] = _parse_interval_env("TIER_3_INTERVAL", (45, 60))
