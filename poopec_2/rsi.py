"""Show Wilder RSI for closed five-minute BTCUSDT spot candles."""

import json
import math
import time
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

from .client import BYBIT_DEMO_URL

STEP = 300_000


def candles(source):
    cutoff = int(time.time() * 1000) // STEP * STEP
    params = dict(symbol="BTCUSDT", limit=1000)
    if source == "bybit":
        url = f"{BYBIT_DEMO_URL}/v5/market/kline"
        params.update(category="spot", interval="5", end=cutoff - 1)
    else:
        url = "https://api.binance.com/api/v3/klines"
        params.update(interval="5m", endTime=cutoff - 1)
    try:
        with urlopen(f"{url}?{urlencode(params)}", timeout=12) as response:
            data = json.load(response)
    except HTTPError as exc:
        detail = exc.read(1024).decode(errors="replace").strip()
        raise ValueError(f"HTTP {exc.code}: {detail or exc.reason}") from exc
    if source == "bybit":
        if data["retCode"] != 0:
            raise ValueError(data["retMsg"])
        data = data["result"]["list"]
    points = {}
    for row in data:
        stamp, close = int(row[0]), float(row[4])
        if not math.isfinite(close) or close <= 0:
            raise ValueError("Invalid close price")
        if stamp < cutoff:
            points[stamp] = close
    if not points:
        raise ValueError("No closed candles returned")
    return sorted(points.items())


def readings(points, period):
    previous = None
    for stamp, close in points:
        value = None
        if previous is None or stamp != previous + STEP:
            count = 0
            gain = loss = 0.0
        else:
            change = close - previous_close
            up, down = max(change, 0), max(-change, 0)
            count += 1
            if count <= period:
                gain += up
                loss += down
                if count == period:
                    gain /= period
                    loss /= period
            else:
                gain += (up - gain) / period
                loss += (down - loss) / period
            if count >= period:
                value = 100 * gain / (gain + loss) if gain + loss else 50.0
        previous, previous_close = stamp, close
        yield stamp, close, value
