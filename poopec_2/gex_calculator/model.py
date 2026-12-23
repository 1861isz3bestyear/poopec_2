# Copyright 2026 anchored-vwam-backtest contributors
"""Validated options snapshots and constant-volatility GEX calculations."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from .option_levels import DEFAULT_LEVEL_RANGE, OptionLevelRange


@dataclass(frozen=True, kw_only=True)
class Option:
    """Linear option with contract OI and underlying units per contract."""

    exchange: str
    expiry: datetime
    strike: float
    side: Literal["call", "put"]
    open_interest: float
    multiplier: float
    iv: float


@dataclass(frozen=True, kw_only=True)
class Snapshot:
    """One asset at one observation time with a common USD spot reference."""

    timestamp: datetime
    asset: Literal["BTC", "ETH"]
    spot: float
    options: tuple[Option, ...]
    valuation_time: datetime | None = None


@dataclass(frozen=True, kw_only=True)
class Exposure:
    """USD delta-notional change per one percent underlying move."""

    strike: float
    call: float
    put: float

    @property
    def net(self) -> float:
        """Exposure under the calls-positive, puts-negative convention."""
        return math.fsum((self.call, self.put))

    @property
    def absolute(self) -> float:
        """Unsigned exposure."""
        return math.fsum((self.call, -self.put))


@dataclass(frozen=True, kw_only=True)
class RankedWalls:
    """Independent call and put strikes ordered by side exposure magnitude."""

    calls: tuple[Exposure, ...]
    puts: tuple[Exposure, ...]


def ranked_walls(
    levels: tuple[Exposure, ...],
    *,
    spot: float,
    level_range: OptionLevelRange = DEFAULT_LEVEL_RANGE,
) -> RankedWalls:
    """Select P1/P2 calls and N1/N2 puts regardless of aggregate GEX sign.

    Returns:
        Up to two strikes per side within the configured range of spot.
        Ties prefer the lower strike; distant strikes are never substituted.

    """
    levels = tuple(
        level
        for level in levels
        if level_range.includes(level.strike, spot=spot)
    )
    return RankedWalls(
        calls=tuple(
            sorted(
                (level for level in levels if level.call > 0),
                key=lambda level: (-level.call, level.strike),
            )[:2]
        ),
        puts=tuple(
            sorted(
                (level for level in levels if level.put < 0),
                key=lambda level: (level.put, level.strike),
            )[:2]
        ),
    )



def positive_number(value: str, *, allow_zero: bool = False) -> float:
    """Parse a finite nonnegative or positive number.

    Returns:
        The validated value.

    Raises:
        ValueError: If the value is outside the permitted numeric domain.

    """
    result = float(value)
    if (
        not math.isfinite(result)
        or result < 0
        or (result == 0 and not allow_zero)
    ):
        msg = "Numbers must be finite and positive (OI may be zero)."
        raise ValueError(msg)
    return result


def exposure(option: Option, snapshot: Snapshot, *, spot: float) -> float:
    """Calculate unsigned Black-Scholes GEX with zero rates and fixed IV.

    Returns:
        USD exposure per one percent price move.

    Raises:
        ValueError: If numeric inputs exceed the supported calculation range.

    """
    valued_at = snapshot.valuation_time or snapshot.timestamp
    if option.expiry <= valued_at:
        return 0.0
    years = (option.expiry - valued_at).total_seconds() / (365 * 86400)
    volatility = option.iv * math.sqrt(years)
    if volatility == 0 or not math.isfinite(volatility):
        msg = "Volatility is outside the supported numeric range."
        raise ValueError(msg)
    d1 = (
        math.log(spot) - math.log(option.strike)
    ) / volatility + volatility / 2
    amount = (
        math.exp(-d1 * d1 / 2)
        / volatility
        / math.sqrt(2 * math.pi)
        * option.open_interest
        * option.multiplier
        * spot
        * 0.01
    )
    if not math.isfinite(amount):
        msg = "Exposure is outside the supported numeric range."
        raise ValueError(msg)
    return amount


def strike_exposures(snapshot: Snapshot) -> tuple[Exposure, ...]:
    """Aggregate calls and puts by strike across the selected contracts.

    Returns:
        Sorted strike exposures.

    """
    values: dict[float, Exposure] = {}
    for option in snapshot.options:
        previous = values.get(
            option.strike, Exposure(strike=option.strike, call=0, put=0)
        )
        amount = exposure(option, snapshot, spot=snapshot.spot)
        values[option.strike] = Exposure(
            strike=option.strike,
            call=math.fsum(
                (previous.call, amount if option.side == "call" else 0)
            ),
            put=math.fsum(
                (previous.put, -amount if option.side == "put" else 0)
            ),
        )
    return tuple(values[key] for key in sorted(values))


