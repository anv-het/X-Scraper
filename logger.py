"""
Logger configuration for X Scraper.

Sets up:
  - Console logging (always)
  - X_log.log file handler (always)
  - blocked.log file handler (created ONLY when a block is first detected)
"""

from __future__ import annotations

import logging
from pathlib import Path

LOG_FMT = "[%(asctime)s] %(levelname)-8s %(message)s"
DATE_FMT = "%Y-%m-%d %H:%M:%S"

_blocked_handler_attached = False


def setup_logging(log_level: str, root_dir: Path) -> None:
    """
    Initialise the root ``xscraper`` logger.

    - Writes all messages to console + ``X_log.log``.
    - ``blocked.log`` is NOT created here — only when :func:`log_block` is
      called for the first time.
    """
    level = getattr(logging, log_level.upper(), logging.INFO)
    logger = logging.getLogger("xscraper")
    logger.setLevel(level)

    # Avoid duplicate handlers on repeated calls
    if logger.handlers:
        return

    formatter = logging.Formatter(LOG_FMT, datefmt=DATE_FMT)

    # Console handler
    console = logging.StreamHandler()
    console.setLevel(level)
    console.setFormatter(formatter)
    logger.addHandler(console)

    # File handler → X_log.log
    log_file = root_dir / "X_log.log"
    fh = logging.FileHandler(str(log_file), encoding="utf-8")
    fh.setLevel(level)
    fh.setFormatter(formatter)
    logger.addHandler(fh)


def get_logger() -> logging.Logger:
    """Return the main application logger."""
    return logging.getLogger("xscraper")


def log_block(root_dir: Path, account: str, reason: str) -> None:
    """
    Log a block / rate-limit event.

    The ``blocked.log`` file is created lazily — only when this function is
    called for the first time, so the file never exists if X never blocks you.
    """
    global _blocked_handler_attached

    blocked_logger = logging.getLogger("xscraper.blocked")

    # Attach the file handler on first block event
    if not _blocked_handler_attached:
        formatter = logging.Formatter(LOG_FMT, datefmt=DATE_FMT)
        blocked_file = root_dir / "blocked.log"
        fh = logging.FileHandler(str(blocked_file), encoding="utf-8")
        fh.setLevel(logging.WARNING)
        fh.setFormatter(formatter)
        blocked_logger.addHandler(fh)
        blocked_logger.propagate = True  # also show on console / X_log.log
        _blocked_handler_attached = True

    blocked_logger.warning(
        "BLOCKED  | account=@%-20s | reason=%s", account, reason[:250],
    )
