"""Read Binance USD-M daily bookDepth archives for the BTCUSDT RSI seed."""

import csv
import io
import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from itertools import groupby
from zipfile import ZipFile


BOOK_RSI_PERIOD = 14


def archive_bars(content, day):
    totals = defaultdict(list)
    with ZipFile(io.BytesIO(content)) as archive:
        name = f"BTCUSDT-bookDepth-{day}.csv"
        with archive.open(name) as raw, io.TextIOWrapper(raw, encoding="utf-8-sig") as stream:
            for stamp, rows in groupby(csv.DictReader(stream), lambda row: row["timestamp"]):
                levels = {}
                for row in rows:
                    percent = float(row["percentage"])
                    if abs(percent) == 3:
                        levels[percent] = float(row["depth"])
                bid, ask = levels.get(-3, 0), levels.get(3, 0)
                if not (math.isfinite(bid) and math.isfinite(ask) and min(bid, ask) > 0):
                    continue
                instant = datetime.fromisoformat(stamp).replace(tzinfo=UTC)
                if instant.date() == day:
                    end = int(instant.timestamp()) // 300 * 300 + 300
                    totals[end].append((bid - ask) / (bid + ask))
    return [(end, sum(values) / len(values)) for end, values in sorted(totals.items())]


def preload(session, now, db):
    cutoff = int(now.timestamp()) // 300 * 300
    count, = db.execute("SELECT COUNT(*) FROM bars WHERE end BETWEEN ? AND ?",
                        (cutoff - BOOK_RSI_PERIOD * 300, cutoff)).fetchone()
    if count == BOOK_RSI_PERIOD + 1:
        return
    db.execute("CREATE TABLE IF NOT EXISTS archive_seed (end INTEGER PRIMARY KEY, mean REAL)")
    for days in (1, 2, 3):
        day = now.date() - timedelta(days=days)
        last, = db.execute("SELECT MAX(end) FROM archive_seed").fetchone()
        if last and last > int(datetime.combine(day, datetime.min.time(), UTC).timestamp()):
            return
        response = session.get("https://data.binance.vision/data/futures/um/daily/bookDepth/"
                               f"BTCUSDT/BTCUSDT-bookDepth-{day}.zip", timeout=15)
        if response.status_code == 404:
            continue
        response.raise_for_status()
        bars = archive_bars(response.content, day)
        # Keep the latest uninterrupted sequence so a missing bar cannot seed a change.
        start = len(bars) - 1
        while start > 0 and bars[start][0] - bars[start-1][0] == 300:
            start -= 1
        if len(bars) - start >= BOOK_RSI_PERIOD + 1:
            with db:
                db.execute("DELETE FROM archive_seed")
                db.executemany("INSERT INTO archive_seed VALUES (?, ?)", bars[start:])
            return
