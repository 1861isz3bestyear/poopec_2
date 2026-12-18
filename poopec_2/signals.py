"""Public market inputs for the BTCUSDT oscillators."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isfinite
from statistics import fmean, pstdev

import requests

from .rsi import readings
from .retest import Candle, calculated_rows

STEP = 300_000
LOOKBACK = 12


@dataclass(frozen=True)
class Signals:
    sample: datetime
    loan_z: float | None
    retest: bool | None
    z_border: float = 1.5

    price_rsi: float | None = None

    def side(self, now: datetime, min_confirmations: int = 3, rsi_min=35, rsi_max=65) -> str | None:
        if not (self.sample <= now < self.sample + timedelta(minutes=5)):
            return None
        if (min_confirmations != 3 or self.z_border != 1.5 or self.retest is not True
                or not rsi_confirmation(self.price_rsi, rsi_min, rsi_max)
                or self.loan_z is None or not isfinite(self.loan_z)):
            return None
        if self.loan_z < -1.5:
            return "Buy"
        if self.loan_z > 1.5:
            return "Sell"
        return None


def loan_score(session, now):
    response = session.get("https://www.okx.com/api/v5/rubik/stat/margin/loan-ratio",
                           params={"ccy": "BTC", "period": "5m"}, timeout=12)
    response.raise_for_status()
    payload = response.json()
    if payload["code"] != "0":
        return None
    points = {}
    for timestamp, value in payload["data"]:
        ratio = float(value)
        if not isfinite(ratio) or ratio < 0:
            return None
        if int(timestamp) < int(now.timestamp() * 1000):
            points[int(timestamp)] = ratio
    stamps = sorted(points)[-25:]
    if len(stamps) < 25 or any(b - a != STEP for a, b in zip(stamps, stamps[1:])):
        return None
    if stamps[-1] != int(now.timestamp() * 1000) - STEP:
        return None
    ratios = [points[t] for t in stamps]
    deviation = pstdev(ratios)
    return (ratios[-1] - fmean(ratios)) / deviation if deviation else None


def fetch_spot_rows(session, end, limit):
    response = session.get("https://api.bybit.com/v5/market/kline", params={
        "category": "spot", "symbol": "BTCUSDT", "interval": "5",
        "end": end - 1, "limit": limit,
    }, timeout=12)
    response.raise_for_status()
    payload = response.json()
    if payload["retCode"] != 0:
        return []
    return sorted(payload["result"]["list"], key=lambda row: int(row[0]))


def spot_rows(session, end, history):
    if history:
        missing = (end - STEP - int(history[-1][0])) // STEP
        if missing == 0:
            return history
        if 0 < missing < 1000:
            extra = fetch_spot_rows(session, end, missing)
            expected = range(end - missing * STEP, end, STEP)
            if [int(row[0]) for row in extra] == list(expected):
                history[:] = (history + extra)[-1000:]
                return history

    rows = fetch_spot_rows(session, end, 1000)
    if history is not None:
        stamps = [int(row[0]) for row in rows]
        if stamps and stamps == list(range(end - len(rows) * STEP, end, STEP)):
            history[:] = rows
        else:
            history.clear()
    return rows


def spot_signals(session, sample, rsi_period, history=None):
    end = int(sample.timestamp() * 1000)
    count = LOOKBACK + 1
    rows = spot_rows(session, end, history)
    recent = rows[-count:]
    stamps = [int(row[0]) for row in recent]
    if not stamps or stamps[-1] != end - STEP:
        return None, None

    bars = []
    retest = None
    if stamps == list(range(end - count * STEP, end, STEP)):
        for row in recent:
            opening, high, low, close = map(float, row[1:5])
            if not (0 < low <= opening <= high and low <= close <= high and isfinite(high)):
                break
            bars.append(Candle(timestamp=int(row[0]), high=high, low=low, close=close))
        else:
            retest = calculated_rows(bars, LOOKBACK)[0].retest

    points = []
    for row in rows:
        try:
            close = float(row[4])
        except (TypeError, IndexError, ValueError):
            continue
        if isfinite(close) and close > 0:
            points.append((int(row[0]), close))
    if not points or points[-1][0] != end - STEP:
        return retest, None
    for _, _, price_rsi in readings(points, rsi_period):
        pass
    return retest, price_rsi


def rsi_confirmation(value, lower, upper):
    return None if value is None else lower < value < upper


def snapshot(session: requests.Session, z_border=1.5, rsi_period=14, history=None) -> Signals:
    if not isfinite(z_border) or z_border <= 0:
        raise ValueError("z border must be finite and positive")
    now = datetime.now(UTC)
    sample = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)
    try:
        loan = loan_score(session, sample)
    except (requests.RequestException, ValueError, TypeError, KeyError, OverflowError, OSError):
        loan = None
    try:
        retest, price_rsi = spot_signals(session, sample, rsi_period, history)
    except (requests.RequestException, OSError, ValueError, TypeError, KeyError, IndexError, OverflowError):
        retest, price_rsi = None, None
    if history is not None and (retest is None or price_rsi is None):
        history.clear()
    return Signals(sample, loan, retest, z_border, price_rsi)
