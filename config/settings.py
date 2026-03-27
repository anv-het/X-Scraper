"""
config/settings.py
==================
Centralised configuration for the X Scraper project.

Exports:
    load_dotenv(path)   — zero-dependency .env file parser
    env / env_bool / env_int / env_float — typed environment getters
    Config (CFG)        — all runtime settings as class attributes
    ROOT_DIR            — absolute Path to the project root
    ACCOUNTS_CSV        — Path to accounts.csv
    DB_PATH             — Path to scraper.db
    IST                 — IST timezone offset
"""

from __future__ import annotations

import os
from datetime import timezone, timedelta
from pathlib import Path

# ──────────────────────────────────────────────────────────────────────────────
# Project root — two levels up from config/settings.py
# ──────────────────────────────────────────────────────────────────────────────
ROOT_DIR = Path(__file__).resolve().parent.parent

# ──────────────────────────────────────────────────────────────────────────────
# .env loader (zero external dependencies)
# ──────────────────────────────────────────────────────────────────────────────

def load_dotenv(path: str | Path | None = None) -> None:
    """Parse a .env file and set environment variables (won't override existing)."""
    env_path = Path(path) if path else ROOT_DIR / ".env"
    if not env_path.exists():
        return
    with open(env_path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            os.environ.setdefault(key, value)


# Always load .env from project root on import
load_dotenv()

# ──────────────────────────────────────────────────────────────────────────────
# Env helpers
# ──────────────────────────────────────────────────────────────────────────────

def env(key: str, default: str = "") -> str:
    return os.environ.get(key, default)

def env_bool(key: str, default: bool = False) -> bool:
    val = env(key, "").lower()
    if val in ("true", "1", "yes"):
        return True
    if val in ("false", "0", "no"):
        return False
    return default

def env_int(key: str, default: int = 0) -> int:
    try:
        return int(env(key, str(default)))
    except ValueError:
        return default

def env_float(key: str, default: float = 0.0) -> float:
    try:
        return float(env(key, str(default)))
    except ValueError:
        return default


# ──────────────────────────────────────────────────────────────────────────────
# Config
# ──────────────────────────────────────────────────────────────────────────────

class Config:
    OUTPUT_DIR: str          = env("OUTPUT_DIR", "output")

    HEADLESS: bool           = env_bool("HEADLESS", True)
    VIEWPORT_WIDTH: int      = env_int("VIEWPORT_WIDTH", 1920)
    VIEWPORT_HEIGHT: int     = env_int("VIEWPORT_HEIGHT", 1080)
    USER_AGENT: str          = env(
        "USER_AGENT",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36",
    )
    BROWSER_LOCALE: str      = env("BROWSER_LOCALE", "en-US")
    BROWSER_TIMEZONE: str    = env("BROWSER_TIMEZONE", "America/New_York")

    CONTINUOUS: bool         = env_bool("CONTINUOUS", False)
    POLL_INTERVAL: int       = env_int("POLL_INTERVAL", 60)

    ACCOUNT_DELAY_MIN: float = env_float("ACCOUNT_DELAY_MIN", 8.0)
    ACCOUNT_DELAY_MAX: float = env_float("ACCOUNT_DELAY_MAX", 20.0)
    RATE_LIMIT_COOLDOWN: int = env_int("RATE_LIMIT_COOLDOWN", 300)

    SCROLL_PAUSE_MIN: float  = env_float("SCROLL_PAUSE_MIN", 1.5)
    SCROLL_PAUSE_MAX: float  = env_float("SCROLL_PAUSE_MAX", 4.0)
    MAX_CONSECUTIVE_EMPTY: int = env_int("MAX_CONSECUTIVE_EMPTY", 15)
    MAX_EMPTY_API_PAGES: int = env_int("MAX_EMPTY_API_PAGES", 3)

    HUMAN_MODE: bool         = env_bool("HUMAN_MODE", True)
    HUMAN_DELAY_MIN: float   = env_float("HUMAN_DELAY_MIN", 0.3)
    HUMAN_DELAY_MAX: float   = env_float("HUMAN_DELAY_MAX", 1.8)
    MOUSE_MOVE_CHANCE: float = env_float("MOUSE_MOVE_CHANCE", 0.4)
    READ_PAUSE_CHANCE: float = env_float("READ_PAUSE_CHANCE", 0.2)
    READ_PAUSE_MIN: float    = env_float("READ_PAUSE_MIN", 1.0)
    READ_PAUSE_MAX: float    = env_float("READ_PAUSE_MAX", 5.0)
    SCROLL_UP_CHANCE: float  = env_float("SCROLL_UP_CHANCE", 0.08)
    HOVER_CHANCE: float      = env_float("HOVER_CHANCE", 0.15)
    HOVER_DURATION_MIN: float = env_float("HOVER_DURATION_MIN", 0.5)
    HOVER_DURATION_MAX: float = env_float("HOVER_DURATION_MAX", 2.0)
    DISTRACTION_CHANCE: float = env_float("DISTRACTION_CHANCE", 0.03)
    DISTRACTION_PAUSE_MIN: float = env_float("DISTRACTION_PAUSE_MIN", 5.0)
    DISTRACTION_PAUSE_MAX: float = env_float("DISTRACTION_PAUSE_MAX", 15.0)

    MAX_TWEETS: int          = env_int("MAX_TWEETS", 0)
    PAGE_LOAD_TIMEOUT: int   = env_int("PAGE_LOAD_TIMEOUT", 60)
    DEFAULT_TIMEOUT: int     = env_int("DEFAULT_TIMEOUT", 30)

    PROXY_ENABLED: bool      = env_bool("PROXY_ENABLED", False)
    PROXIES: list[str]       = [
        p.strip() for p in env("PROXIES", "").split(",") if p.strip()
    ]

    LOG_LEVEL: str           = env("LOG_LEVEL", "INFO")

    # ── Authenticated API mode ─────────────────────────────────────────────
    USE_AUTH_API: bool       = env_bool("USE_AUTH_API", False)
    X_USERNAME: str          = env("X_USERNAME", "")
    X_PASSWORD: str          = env("X_PASSWORD", "")
    X_EMAIL: str             = env("X_EMAIL", "")
    X_TEST_ACCOUNT: str      = env("X_TEST_ACCOUNT", "BBCWorld")
    SESSION_FILE: str        = env("SESSION_FILE", "sessions/session.json")
    SCRAPE_FROM_YEAR: int    = env_int("SCRAPE_FROM_YEAR", 0)

    # Output toggles
    SAVE_JSON: bool          = env_bool("SAVE_JSON", True)
    SAVE_CSV: bool           = env_bool("SAVE_CSV", True)

    # ── Tweet Ranking ───────────────────────────────────────────────────────
    ENABLE_RANKING: bool     = env_bool("ENABLE_RANKING", False)


CFG = Config()
ACCOUNTS_CSV = ROOT_DIR / "accounts.csv"
DB_PATH = ROOT_DIR / "scraper.db"

# IST offset
IST = timezone(timedelta(hours=5, minutes=30))
