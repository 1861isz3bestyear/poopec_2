"""Private state paths and one-time import of the bot's earlier depth store."""

import os
import sqlite3
from pathlib import Path


def state_root():
    if directory := os.getenv("STATE_DIRECTORY"):
        return Path(directory)
    return Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state") / "poopec_2"


def connect(root):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(root / "poopec_2.sqlite3", timeout=15, uri=True)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='bars'").fetchone():
            legacy = root / "book.sqlite"
            if legacy.is_file():
                db.execute("ATTACH DATABASE ? AS old", (legacy.resolve().as_uri() + "?mode=ro",))
            with db:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name='bars'").fetchone():
                    db.execute("CREATE TABLE bars (end INTEGER PRIMARY KEY, total REAL NOT NULL, "
                               "samples INTEGER NOT NULL, last_slot INTEGER NOT NULL)")
                    if legacy.is_file():
                        db.execute("INSERT INTO bars SELECT * FROM old.bars")
                        if db.execute("SELECT 1 FROM old.sqlite_master WHERE name='archive_seed'").fetchone():
                            db.execute("CREATE TABLE archive_seed (end INTEGER PRIMARY KEY, mean REAL)")
                            db.execute("INSERT INTO archive_seed SELECT * FROM old.archive_seed")
            if legacy.is_file():
                db.execute("DETACH DATABASE old")
        return db
    except BaseException:
        db.close()
        raise
