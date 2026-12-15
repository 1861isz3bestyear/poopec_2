"""Durable decisions and exchange ownership for the live trader."""

import fcntl
import json
import time
from contextlib import closing, contextmanager
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

from .client import PendingEntry
from .state import connect


@contextmanager
def trading_journal(directory: Path, fingerprint: str, pair="default"):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / f"{pair}.instance.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another poopec_2 trader holds the instance lock") from exc
        with closing(connect(directory)) as db:
            yield Journal(db, fingerprint, pair)


class Journal:
    def __init__(self, db, fingerprint, pair="default"):
        self.db = db
        self.pair = pair
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS config (pair TEXT PRIMARY KEY, fingerprint TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS decisions (
                pair TEXT NOT NULL, candle TEXT NOT NULL, signal TEXT NOT NULL, symbol TEXT,
                intent TEXT, phase TEXT NOT NULL CHECK(phase IN
                ('skipped','pending','owned','closed')), PRIMARY KEY(pair,candle))""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS active_entry
                ON decisions (pair) WHERE phase IN ('pending','owned')""")
            db.execute("CREATE TABLE IF NOT EXISTS entry_clock "
                       "(id INTEGER PRIMARY KEY CHECK(id=1), submitted REAL NOT NULL)")
            db.execute("INSERT OR IGNORE INTO config VALUES (?,?)", (pair, fingerprint))
            previous, = db.execute("SELECT fingerprint FROM config WHERE pair=?", (pair,)).fetchone()
            if previous != fingerprint:
                raise ValueError("Account or settings differ from the live trading journal")

    def processed(self, candle):
        return (
            self.db.execute(
                "SELECT 1 FROM decisions WHERE pair=? AND candle=?", (self.pair, candle)
            ).fetchone()
            is not None
        )

    def entered(self):
        return (
            self.db.execute(
                "SELECT 1 FROM decisions WHERE pair=? AND intent IS NOT NULL AND phase != 'skipped' LIMIT 1", (self.pair,)
            ).fetchone()
            is not None
        )

    def last_submission(self):
        row = self.db.execute("SELECT submitted FROM entry_clock WHERE id=1").fetchone()
        if row:
            return row[0]
        # Older journals only recorded the five-minute window. Its end is
        # the latest possible submission time for a valid signal.
        return self.db.execute("SELECT unixepoch(MAX(candle)) + 300 FROM decisions "
                               "WHERE intent IS NOT NULL AND phase != 'skipped'").fetchone()[0]

    def cooling_down(self, seconds):
        last = self.last_submission()
        return bool(seconds and last is not None and time.time() < last + seconds)

    def record(self, candle, signal, symbol, entry=None, gap_seconds=300):
        with self.db:
            if entry is not None:
                self.db.execute("BEGIN IMMEDIATE")
                if self.cooling_down(gap_seconds):
                    return False
                self.db.execute("INSERT OR REPLACE INTO entry_clock VALUES (1, ?)", (time.time(),))
            self.db.execute(
                "INSERT INTO decisions VALUES (?,?,?,?,?,?)",
                (
                    self.pair, candle,
                    json.dumps(asdict(signal), default=str),
                    symbol,
                    json.dumps(asdict(entry), default=str) if entry else None,
                    "pending" if entry else "skipped",
                ),
            )

        return True

    def active(self):
        row = self.db.execute(
            "SELECT candle,symbol,intent,phase FROM decisions WHERE pair=? AND phase IN ('pending','owned')", (self.pair,)
        ).fetchone()
        if row is None:
            return None
        candle, symbol, content, phase = row
        values = json.loads(content)
        for key in ("quantity", "stop", "target"):
            amount = Decimal(values[key])
            if not amount.is_finite() or amount <= 0:
                raise ValueError("Invalid journal entry amount")
            values[key] = amount
        if values["side"] not in ("Buy", "Sell") or not values["link"]:
            raise ValueError("Invalid journal order identity")
        return candle, symbol, PendingEntry(**values), phase

    def transition(self, candle, phase):
        with self.db:
            self.db.execute(
                "UPDATE decisions SET phase=? WHERE pair=? AND candle=?", (phase, self.pair, candle)
            )
