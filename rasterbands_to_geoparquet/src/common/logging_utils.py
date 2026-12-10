"""Shared file logging setup for command-line tools."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def configure_logging(
    logger: logging.Logger,
    log_path: str | Path,
    *,
    stdout: bool = False,
) -> Path:
    """Send ``logger`` INFO output to ``log_path`` and optionally stdout.

    Any handlers previously attached to ``logger`` are closed first, so this
    can be called once per run without duplicating output.
    """
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    close_logging(logger)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    formatter = logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE_FORMAT)
    handlers: list[logging.Handler] = [logging.FileHandler(path, encoding="utf-8")]
    if stdout:
        handlers.insert(0, logging.StreamHandler(sys.stdout))
    for handler in handlers:
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    return path


def close_logging(logger: logging.Logger) -> None:
    """Close and remove every handler attached to ``logger``."""
    for handler in tuple(logger.handlers):
        handler.close()
        logger.removeHandler(handler)
