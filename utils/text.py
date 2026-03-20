"""
utils/text.py
=============
Shared text-cleaning and time-conversion helpers.

Used by auth_scraper, async_fetcher, and dom_scraper so the logic
lives in exactly one place.
"""

from __future__ import annotations

import html
import os
import re
from datetime import datetime, timezone, timedelta

# IST offset (UTC+5:30)
IST = timezone(timedelta(hours=5, minutes=30))


# ──────────────────────────────────────────────────────────────────────────────
# Text cleaning
# ──────────────────────────────────────────────────────────────────────────────

def clean_text(text: str) -> str:
    """
    Normalize tweet text:
    - Decode residual HTML entities (e.g. &amp; → &)
    - Strip invisible Unicode bidirectional/format control characters
    - Normalize line endings and collapse excess blank lines
    - Strip leading/trailing whitespace
    """
    if not text:
        return text
    text = html.unescape(text)
    text = re.sub(r'[\u200b-\u200d\u200e\u200f\u202a-\u202f\u2060-\u206f\ufeff]', '', text)
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    text = re.sub(r'\n{3,}', '\n\n', text)
    text = re.sub(r'[ \t]{2,}', ' ', text)
    return text.strip()


# ──────────────────────────────────────────────────────────────────────────────
# Time helpers
# ──────────────────────────────────────────────────────────────────────────────

def utc_to_ist(utc_str: str) -> dict:
    """
    Convert a UTC ISO-8601 timestamp to IST date & time strings.
    Returns ``{"date": "24-Feb-2026", "time": "10:24:35 AM IST"}``.
    Used by the DOM scraper.
    """
    if not utc_str:
        return {"date": "", "time": ""}
    try:
        dt = datetime.fromisoformat(utc_str.replace("Z", "+00:00")).astimezone(IST)
        return {
            "date": dt.strftime("%d-%b-%Y"),
            "time": dt.strftime("%I:%M:%S %p IST"),
        }
    except Exception:
        return {"date": "", "time": ""}


def utc_twitter_to_ist(created_at: str) -> dict:
    """
    Parse Twitter's ``created_at`` format: ``'Tue Feb 24 08:08:46 +0000 2026'``
    Returns ``{"date": "24-Feb-2026", "time": "01:38:46 PM IST", "display": "Feb 24"}``.
    Used by auth_scraper and async_fetcher.
    """
    if not created_at:
        return {"date": "", "time": "", "display": ""}
    try:
        dt = datetime.strptime(created_at, "%a %b %d %H:%M:%S +0000 %Y")
        dt = dt.replace(tzinfo=timezone.utc).astimezone(IST)
        now_year = datetime.now(IST).year
        month_day = dt.strftime("%b %d")
        day_no_zero = month_day.split()[1].lstrip("0") or "0"
        display = f"{month_day.split()[0]} {day_no_zero}"
        if dt.year != now_year:
            display = f"{display}, {dt.year}"
        return {
            "date": dt.strftime("%d-%b-%Y"),
            "time": dt.strftime("%I:%M:%S %p IST"),
            "display": display,
        }
    except Exception:
        return {"date": "", "time": "", "display": ""}


def ist_now_str() -> str:
    """Return current IST as ``'24-Feb-2026 10:24:35 AM IST'``."""
    return datetime.now(IST).strftime("%d-%b-%Y %I:%M:%S %p IST")


def now_ist() -> datetime:
    """Return current datetime in IST."""
    return datetime.now(IST)
