"""Consume closed Binance futures imbalance bars recorded by koopec_hands."""

import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path


def book_reading(as_of):
    path = Path(os.getenv("POOPEC_BOOK_DB", "/var/lib/koopec/oscillators.sqlite"))
    where = """FROM oscillator_samples
               WHERE exchange='binance' AND symbol='BTCUSDT' AND frame_seconds=300
                 AND indicator='book_imbalance' AND end_second <= ?"""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        cutoff = (int(as_of.timestamp()),)
        db.execute("BEGIN")
        latest = db.execute("SELECT end_second, mean, rsi " + where
                            + " ORDER BY end_second DESC LIMIT 1", cutoff).fetchone()
        if latest is None:
            raise ValueError("No closed koopec_hands BTCUSDT imbalance bars")
        end, mean, score = latest
        if mean is None or not -1 <= mean <= 1:
            raise ValueError("Missing or invalid closed book imbalance")
        if score is None:
            # The feed's in-memory RSI can be cold after its own restart.
            rows = db.execute("SELECT mean " + where + " AND mean IS NOT NULL ORDER BY end_second", cutoff)
            score = historical_rsi(value for value, in rows)
        if not 0 <= score <= 100:
            raise ValueError("Invalid book RSI")
        return datetime.fromtimestamp(end, UTC), mean, score


def historical_rsi(means):
    previous = None
    gain = loss = 0.0
    changes = 0
    for value in means:
        if not -1 <= value <= 1:
            raise ValueError("Invalid historical book imbalance")
        if previous is not None:
            delta = value - previous
            changes += 1
            if changes <= 25:
                gain += max(delta, 0)
                loss += max(-delta, 0)
                if changes == 25:
                    gain /= 25
                    loss /= 25
            else:
                gain = (24 * gain + max(delta, 0)) / 25
                loss = (24 * loss + max(-delta, 0)) / 25
        previous = value
    if changes < 25:
        raise ValueError("Book RSI needs 26 recorded five-minute bars in POOPEC_BOOK_DB")
    if loss <= 1e-12:
        return 100.0 if gain > 1e-12 else 50.0
    return 100 - 100 / (1 + gain / loss)
