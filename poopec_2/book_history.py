"""Sample Binance futures depth and persist five-minute bars in bot-owned state."""

import logging
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from threading import Event, Thread

from zipfile import BadZipFile

import requests

from .book_archive import BOOK_RSI_PERIOD, preload
from .state import connect, state_root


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
            try:
                with closing(database()) as db:
                    preload(session, datetime.now(UTC), db)
            except (BadZipFile, requests.RequestException, OSError, sqlite3.Error,
                    KeyError, TypeError, ValueError) as exc:
                logging.warning("Book history preload failed: %s", exc)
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
    with closing(database()) as db:
        rows = db.execute("SELECT end, total/samples FROM bars WHERE end <= ? "
                          "ORDER BY end DESC LIMIT 1000", (int(as_of.timestamp()),)).fetchall()
    history = []
    for end, value in rows:
        if history and history[-1][0] - end != 300:
            break
        history.append((end, value))
    values = [value for _, value in reversed(history)]
    seed = []
    if 0 < len(history) < 1000:
        with closing(database()) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='archive_seed'").fetchone():
                seed = [row[0] for row in db.execute(
                    "SELECT mean FROM archive_seed WHERE end BETWEEN ? AND ? ORDER BY end",
                    (history[-1][0] - 4*86400, history[-1][0] - 300))]
    score = historical_rsi(values, seed)
    end, value = history[0]
    return datetime.fromtimestamp(end, UTC), value, score


def historical_rsi(means, seed=()):
    previous = None
    gain = loss = 0.0
    changes = 0
    # Carry smoothed gains and losses across the archive/live boundary, but
    # never count the difference between the two feeds as a market move.
    for value in [*seed, None, *means]:
        if value is None:
            previous = None
            continue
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
