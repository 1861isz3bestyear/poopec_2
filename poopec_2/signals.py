"""Public market inputs for the three BTCUSDT oscillators."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isfinite
from statistics import fmean, pstdev

import requests

from .book_history import book_reading

from .rsi import candles, readings, STEP

@dataclass(frozen=True)
class Signals:
    sample: datetime
    book_time: datetime
    loan_z: float | None
    book_rsi: float
    rsi: float | None
    z_border: float = 1.5
    book_imbalance: float | None = None

    def side(self, now: datetime, min_confirmations: int = 2) -> str | None:
        if not (self.sample <= now < self.sample + timedelta(minutes=5)):
            return None
        if not timedelta() <= now - self.book_time <= timedelta(seconds=600):
            return None
        if min_confirmations == 2 and any(
            value is None or not isfinite(value) for value in (self.book_rsi, self.loan_z, self.rsi)
        ):
            return None
        book = _direction(self.book_rsi)
        loan = 0 if self.loan_z is None else int(self.loan_z < -self.z_border) - int(self.loan_z > self.z_border)
        confirmation = 0 if self.rsi is None else int(self.rsi < 40) - int(self.rsi > 60)
        votes = (book, loan, confirmation)
        if -1 not in votes and votes.count(1) >= min_confirmations:
            return "Buy"
        if 1 not in votes and votes.count(-1) >= min_confirmations:
            return "Sell"
        return None


def _direction(rate: float | None) -> int:
    if rate is None:
        return 0
    return int(rate >= 70) - int(rate <= 30)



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
        points[int(timestamp)] = ratio
    stamps = sorted(points)[-25:]
    if len(stamps) < 25 or any(b - a != STEP for a, b in zip(stamps, stamps[1:])):
        return None
    if not 0 <= now.timestamp() * 1000 - stamps[-1] < 2 * STEP:
        return None
    ratios = [points[t] for t in stamps]
    deviation = pstdev(ratios)
    return (ratios[-1] - fmean(ratios)) / deviation if deviation else None


def snapshot(session: requests.Session, z_border=1.5) -> Signals:
    if not isfinite(z_border) or z_border <= 0:
        raise ValueError("z border must be finite and positive")
    now = datetime.now(UTC)
    sample = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)
    try:
        loan = loan_score(session, now)
    except (requests.RequestException, ValueError, TypeError, KeyError, OverflowError, OSError):
        loan = None
    rsi = None
    try:
        stamp, _, value = list(readings(candles("binance"), 14))[-1]
        if stamp + STEP == int(sample.timestamp()) * 1000:
            rsi = value
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError):
        pass
    book_time, imbalance, book_rsi = book_reading(sample)
    return Signals(sample, book_time, loan, book_rsi, rsi, z_border, imbalance)
