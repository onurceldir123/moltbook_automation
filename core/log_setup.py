"""Logging configuration for the Moltbook automation system."""

from __future__ import annotations

import logging
import os
import sys

LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)-22s | %(message)s"
LOG_DATE = "%Y-%m-%d %H:%M:%S"
ACTIVITY_FORMAT = "%(asctime)s | %(message)s"


def setup_logging(interactive: bool = False) -> logging.Logger:
    """Configure logging. In interactive mode, logs go to file only."""
    root = logging.getLogger("moltbook")
    root.setLevel(logging.DEBUG)

    if interactive:
        # Interactive mode: file only, terminal stays clean for chat
        file_handler = logging.FileHandler("moltbook.log", encoding="utf-8")
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE))
        root.addHandler(file_handler)
    else:
        # Normal mode: console output
        console = logging.StreamHandler(sys.stdout)
        console.setLevel(logging.INFO)
        console.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE))
        root.addHandler(console)

    return root


def setup_activity_logger(log_file: str = "activity.log", interactive: bool = False) -> logging.Logger:
    """Separate logger that records every agent action (comments, posts, DMs, upvotes)."""
    act = logging.getLogger("moltbook.activity")
    act.setLevel(logging.INFO)
    act.propagate = False

    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(logging.Formatter(ACTIVITY_FORMAT, datefmt=LOG_DATE))
    act.addHandler(handler)

    if not interactive:
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(logging.Formatter(ACTIVITY_FORMAT, datefmt=LOG_DATE))
        act.addHandler(console)

    return act


def setup_report_logger(report_dir: str = "report_log", interactive: bool = False) -> logging.Logger:
    """Separate logger that records periodic agent reports into report_log/ directory."""
    os.makedirs(report_dir, exist_ok=True)

    rpt = logging.getLogger("moltbook.reports")
    rpt.setLevel(logging.INFO)
    rpt.propagate = False

    log_path = os.path.join(report_dir, "reports.log")
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter(ACTIVITY_FORMAT, datefmt=LOG_DATE))
    rpt.addHandler(handler)

    if not interactive:
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(logging.Formatter(ACTIVITY_FORMAT, datefmt=LOG_DATE))
        rpt.addHandler(console)

    return rpt
