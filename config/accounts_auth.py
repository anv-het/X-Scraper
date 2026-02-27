"""
config/accounts_auth.py
=======================
Parse multiple X (Twitter) login credentials from .env.

Supports two formats in the .env file:

Format A — Numbered credentials (recommended):
    X_ACCOUNT_1_USERNAME=anv97186
    X_ACCOUNT_1_PASSWORD=prapti1324
    X_ACCOUNT_1_EMAIL=anvpraptim@gmail.com
    X_ACCOUNT_2_USERNAME=Anvtech_scraper
    X_ACCOUNT_2_PASSWORD=Anv@2026
    X_ACCOUNT_2_EMAIL=anvhet@gmail.com

Format B — Repeated keys (legacy, parsed raw from .env):
    X_USERNAME=anv97186
    X_PASSWORD=prapti1324
    X_EMAIL=anvpraptim@gmail.com
    X_USERNAME=Anvtech_scraper
    ...

Exports:
    XCredential  — dataclass for one account's credentials
    load_all_x_credentials() → list[XCredential]
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import List


@dataclass
class XCredential:
    """One X (Twitter) account's login credentials."""
    username: str
    password: str
    email: str
    index: int  # 1-based

    @property
    def session_name(self) -> str:
        return f"session_{self.index}_{self.username}"

    @property
    def session_filename(self) -> str:
        return f"session_{self.index}_{self.username}.json"


def load_all_x_credentials(env_path: Path | None = None) -> List[XCredential]:
    """
    Parse ALL X credentials from .env, supporting both numbered and
    repeated-key formats.  Returns a list of XCredential objects.
    """
    from config.settings import ROOT_DIR

    env_file = Path(env_path) if env_path else ROOT_DIR / ".env"
    if not env_file.exists():
        return []

    lines = env_file.read_text(encoding="utf-8").splitlines()

    # ── Try Format A first: X_ACCOUNT_N_USERNAME ──────────────────────────
    numbered: dict[int, dict[str, str]] = {}
    numbered_pattern = re.compile(
        r"^X_ACCOUNT_(\d+)_(USERNAME|PASSWORD|EMAIL)\s*=\s*(.+)$", re.IGNORECASE
    )
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = numbered_pattern.match(line)
        if m:
            idx = int(m.group(1))
            field = m.group(2).upper()
            value = m.group(3).strip().strip("'\"")
            numbered.setdefault(idx, {})[field] = value

    if numbered:
        creds = []
        for idx in sorted(numbered.keys()):
            entry = numbered[idx]
            if "USERNAME" in entry and "PASSWORD" in entry:
                creds.append(XCredential(
                    username=entry["USERNAME"],
                    password=entry["PASSWORD"],
                    email=entry.get("EMAIL", ""),
                    index=idx,
                ))
        if creds:
            return creds

    # ── Format B: repeated X_USERNAME / X_PASSWORD / X_EMAIL ──────────────
    # The raw .env parser only takes the FIRST, so we manually scan for all.
    groups: list[dict[str, str]] = []
    current: dict[str, str] = {}

    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().upper()
        value = value.strip().strip("'\"")

        if key == "X_USERNAME":
            # Start a new group if we already have a username
            if "USERNAME" in current:
                groups.append(current)
                current = {}
            current["USERNAME"] = value
        elif key == "X_PASSWORD" and "USERNAME" in current:
            current["PASSWORD"] = value
        elif key == "X_EMAIL" and "USERNAME" in current:
            current["EMAIL"] = value

    if "USERNAME" in current:
        groups.append(current)

    creds = []
    for idx, entry in enumerate(groups, start=1):
        if "USERNAME" in entry and "PASSWORD" in entry:
            creds.append(XCredential(
                username=entry["USERNAME"],
                password=entry["PASSWORD"],
                email=entry.get("EMAIL", ""),
                index=idx,
            ))

    return creds
