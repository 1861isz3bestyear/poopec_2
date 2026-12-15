"""Public market inputs for the three BTCUSDT oscillators."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum
from math import isfinite
from statistics import mean, pstdev

import requests

from .book_history import book_reading

from .bitget import fetch_growth, growth_momentum
from .rsi import candles, readings, STEP

class ConfirmationRule(Enum):
    FLOW = "imbalance or margin-loan"
    EITHER = "RSI + (imbalance or margin-loan)"


@dataclass(frozen=True)
class Signals:
    sample: datetime
    book_time: datetime
    loan_z: float | None
    book_rsi: float
    rsi: float | None
    z_border: float = 1.5
    book_imbalance: float | None = None

    def side(self, now: datetime, rule: ConfirmationRule = ConfirmationRule.EITHER) -> str | None:
        if not (self.sample <= now < self.sample + timedelta(minutes=5)):
            return None
        if not timedelta() <= now - self.book_time <= timedelta(seconds=600):
            return None
        book = _direction(self.book_rsi)
        loan = 0 if self.loan_z is None else int(self.loan_z > self.z_border) - int(self.loan_z < -self.z_border)
        confirmation = 0 if self.rsi is None else int(self.rsi < 40) - int(self.rsi > 60)
        if book * loan < 0:
            return None
        direction = book or loan
        if not direction or (rule is not ConfirmationRule.FLOW and confirmation != direction):
            return None
        return "Buy" if direction == 1 else "Sell"


def _direction(rate: float | None) -> int:
    if rate is None:
        return 0
    return int(rate > 70) - int(rate < 30)



def loan_score(points, now):
    if not points or not timedelta() <= now - points[-1].timestamp < timedelta(hours=2):
        return None
    # 24 hourly growth points produce 11 consecutive 14-hour momentum values.
    rates = growth_momentum(points, period="24h")[-11:]
    if len(rates) != 11 or None in rates:
        return None
    deviation = pstdev(rates)
    return (rates[-1] - mean(rates)) / deviation if deviation else 0.0


def snapshot(session: requests.Session, z_border=1.5) -> Signals:
    if not isfinite(z_border) or z_border <= 0:
        raise ValueError("z border must be finite and positive")
    now = datetime.now(UTC)
    sample = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)
    try:
        loan = loan_score(fetch_growth("BTC", period="24h"), now)
    except (requests.RequestException, ValueError, TypeError, OverflowError, OSError):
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
