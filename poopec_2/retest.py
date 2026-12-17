# Copyright (c) 2026 Retest Oscillator contributors.
"""Calculate retests against the preceding five-minute wick range."""

from dataclasses import dataclass

INTERVAL_MINUTES = 5


@dataclass(frozen=True, kw_only=True)
class Candle:
    """Validated five-minute price bar."""

    timestamp: int
    high: float
    low: float
    close: float


@dataclass(frozen=True, kw_only=True)
class Reading:
    """Price and prior levels for one observation."""

    candle: Candle
    peak: Candle
    trough: Candle
    retest: bool


def calculated_rows(candles: list[Candle], lookback: int) -> list[Reading]:
    """Confirm contact only after the previous candle was wholly inside.

    Returns:
        One reading per candle after warmup.

    """
    rows: list[Reading] = []
    for index in range(lookback, len(candles)):
        history = candles[index - lookback : index]
        peak = max(reversed(history), key=lambda bar: bar.high)
        trough = min(reversed(history), key=lambda bar: bar.low)
        previous, candle = history[-1], candles[index]
        high = (
            previous.high < peak.high * 0.998 <= candle.high
            and candle.low <= peak.high * 1.002
        )
        low = (
            previous.low > trough.low * 1.002 >= candle.low
            and candle.high >= trough.low * 0.998
        )
        rows.append(
            Reading(
                candle=candle,
                peak=peak,
                trough=trough,
                retest=high or low,
            )
        )
    return rows
