"""Private state paths for the trading journal."""

import os
import sqlite3
from pathlib import Path


def state_root():
    if directory := os.getenv("STATE_DIRECTORY"):
        return Path(directory)
    return Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state") / "poopec_2"


def connect(root):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return sqlite3.connect(root / "poopec_2.sqlite3", timeout=15, uri=True)
