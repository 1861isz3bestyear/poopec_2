"""Public market inputs for the two BTCUSDT oscillators."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isfinite
from statistics import fmean, pstdev

import requests

from .retest import Candle, calculated_rows

STEP = 300_000
LOOKBACK = 12


@dataclass(frozen=True)
class Signals:
    sample: datetime
    loan_z: float | None
    retest: bool | None
    z_border: float = 1.5

    def side(self, now: datetime, min_confirmations: int = 2) -> str | None:
        if not (self.sample <= now < self.sample + timedelta(minutes=5)):
            return None
        if (min_confirmations != 2 or self.z_border != 1.5 or self.retest is not True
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


def retest_flag(session, sample):
    end = int(sample.timestamp() * 1000)
    count = LOOKBACK + 1
    response = session.get("https://api.bybit.com/v5/market/kline", params={
        "category": "spot", "symbol": "BTCUSDT", "interval": "5",
        "end": end - 1, "limit": count,
    }, timeout=12)
    response.raise_for_status()
    payload = response.json()
    if payload["retCode"] != 0:
        return None
    bars = []
    for row in payload["result"]["list"]:
        opening, high, low, close = map(float, row[1:5])
        if not (0 < low <= opening <= high and low <= close <= high and isfinite(high)):
            return None
        bars.append(Candle(timestamp=int(row[0]), high=high, low=low, close=close))
    bars.sort(key=lambda bar: bar.timestamp)
    if [bar.timestamp for bar in bars] != list(range(end - count * STEP, end, STEP)):
        return None
    return calculated_rows(bars, LOOKBACK)[0].retest


def snapshot(session: requests.Session, z_border=1.5) -> Signals:
    if not isfinite(z_border) or z_border <= 0:
        raise ValueError("z border must be finite and positive")
    now = datetime.now(UTC)
    sample = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)
    try:
        loan = loan_score(session, sample)
    except (requests.RequestException, ValueError, TypeError, KeyError, OverflowError, OSError):
        loan = None
    try:
        retest = retest_flag(session, sample)
    except (requests.RequestException, OSError, ValueError, TypeError, KeyError, IndexError, OverflowError):
        retest = None
    return Signals(sample, loan, retest, z_border)
