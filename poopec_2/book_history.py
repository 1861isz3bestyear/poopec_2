"""Sample Binance futures depth and persist five-minute bars in bot-owned state."""

import logging
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from threading import Event, Thread

import requests

from .state import connect, state_root


BOOK_RSI_PERIOD = 25
MIN_SAMPLED_SLOTS = 48  # 80% of the 60 five-second slots in a bar.


def database():
    return connect(state_root())


def record_depth(session):
    response = session.get("https://fapi.binance.com/fapi/v1/depth",
                           params={"symbol": "BTCUSDT", "limit": 1000}, timeout=10)
    response.raise_for_status()
    depth = response.json()
    bids, asks = [[(Decimal(p), Decimal(q)) for p, q in depth[side]]
                  for side in ("bids", "asks")]
    if not bids or not asks or bids[0][0] >= asks[0][0]:
        raise ValueError("Invalid Binance depth snapshot")
    mid = (bids[0][0] + asks[0][0]) / 2
    band = min(mid * Decimal("0.03"), mid - bids[-1][0], asks[-1][0] - mid)
    bid = sum(q for p, q in bids if p >= mid - band)
    ask = sum(q for p, q in asks if p <= mid + band)
    if bid <= 0 or ask <= 0:
        raise ValueError("Missing depth in symmetric price band")
    stamp = int(depth["E"]) // 1000
    end = stamp // 300 * 300 + 300
    with closing(database()) as db, db:
        db.execute("INSERT INTO bars VALUES (?, ?, 1, ?) ON CONFLICT(end) DO UPDATE SET "
                   "total=total+excluded.total, samples=samples+1, last_slot=excluded.last_slot "
                   "WHERE excluded.last_slot > bars.last_slot",
                   (end, float((bid - ask) / (bid + ask)), stamp // 5))


@contextmanager
def sampling(loop):
    stop = Event()

    def collect():
        with requests.Session() as session:
            while not stop.is_set():
                try:
                    record_depth(session)
                except (requests.RequestException, OSError, sqlite3.Error, KeyError,
                        ArithmeticError, TypeError, ValueError) as exc:
                    logging.warning("Book sampling failed: %s", exc)
                if not loop or stop.wait(5):
                    return

    thread = Thread(target=collect, name="binance-depth", daemon=True)
    thread.start()
    try:
        if not loop:
            thread.join()
        yield
    finally:
        stop.set()
        thread.join()


def book_reading(as_of):
    cutoff = int(as_of.timestamp()) // 300 * 300
    with closing(database()) as db:
        rows = db.execute("SELECT end, total/samples, samples, last_slot FROM bars WHERE end <= ? "
                          "ORDER BY end DESC LIMIT 1000", (cutoff,)).fetchall()
    values = []
    expected = cutoff
    for end, mean, samples, last_slot in rows:
        if end != expected or samples < MIN_SAMPLED_SLOTS or last_slot * 5 < end - 15:
            break
        values.append(mean)
        expected -= 300
    score = historical_rsi(reversed(values))
    _, mean, _, last_slot = rows[0]
    return datetime.fromtimestamp(last_slot * 5, UTC), mean, score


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
            if changes <= BOOK_RSI_PERIOD:
                gain += max(delta, 0)
                loss += max(-delta, 0)
                if changes == BOOK_RSI_PERIOD:
                    gain /= BOOK_RSI_PERIOD
                    loss /= BOOK_RSI_PERIOD
            else:
                gain = ((BOOK_RSI_PERIOD - 1) * gain + max(delta, 0)) / BOOK_RSI_PERIOD
                loss = ((BOOK_RSI_PERIOD - 1) * loss + max(-delta, 0)) / BOOK_RSI_PERIOD
        previous = value
    if changes < BOOK_RSI_PERIOD:
        raise ValueError(f"Book RSI needs {BOOK_RSI_PERIOD + 1} recorded five-minute bars")
    if loss <= 1e-12:
        return 100.0 if gain > 1e-12 else 50.0
    return 100 - 100 / (1 + gain / loss)
