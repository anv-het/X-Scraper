"""
db/sqlite_store.py
==================
SQLite-based deduplication for scraped tweet URLs.

Stores every scraped tweet URL so duplicates are never collected,
even across restarts.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def init_db(db_path: Path) -> sqlite3.Connection:
    """Create / open the SQLite dedup database."""
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scraped_tweets (
            tweet_url   TEXT PRIMARY KEY,
            account     TEXT NOT NULL,
            scraped_at  TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def is_url_scraped(conn: sqlite3.Connection, url: str) -> bool:
    """Return True if *url* has already been scraped."""
    row = conn.execute(
        "SELECT 1 FROM scraped_tweets WHERE tweet_url = ?", (url,)
    ).fetchone()
    return row is not None


def mark_url_scraped(conn: sqlite3.Connection, url: str, account: str) -> None:
    """Record *url* as scraped for *account*."""
    conn.execute(
        "INSERT OR IGNORE INTO scraped_tweets (tweet_url, account, scraped_at) "
        "VALUES (?, ?, ?)",
        (url, account, datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()


def get_scraped_urls(conn: sqlite3.Connection, account: str) -> set[str]:
    """Return all previously scraped URLs for *account*."""
    rows = conn.execute(
        "SELECT tweet_url FROM scraped_tweets WHERE account = ?", (account,)
    ).fetchall()
    return {r[0] for r in rows}
