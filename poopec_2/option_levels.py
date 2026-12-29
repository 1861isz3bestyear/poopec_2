"""Hourly BTC option strikes used to confirm market entries."""

import csv
import time
import math
from decimal import Decimal

from .gex_calculator.deribit import fetch_snapshot
from .gex_calculator.model import ranked_walls, strike_exposures


def option_levels_confirm(current, strikes, target):
    lower, upper = sorted((current, target))
    return not any(lower < strike < upper for strike in strikes)


def levels(session):
    snapshot = fetch_snapshot(session, asset="BTC").snapshot
    exposures = strike_exposures(snapshot)
    walls = ranked_walls(exposures, spot=snapshot.spot)
    strikes = sorted({Decimal(str(wall.strike)) for wall in (*walls.calls, *walls.puts)})
    net = math.fsum(e.net for e in exposures)
    gross = math.fsum(e.absolute for e in exposures)
    exposure = {"snapshot_utc": snapshot.timestamp.isoformat(), "index": snapshot.spot,
                "contracts": len(snapshot.options), "net_gex": net, "gross_gex": gross,
                "gex_balance": net / gross if gross else None}
    for prefix, ranked, side in (("p", walls.calls, "call"), ("n", walls.puts, "put")):
        for i in range(2):
            wall = ranked[i] if i < len(ranked) else None
            name = f"{prefix}{i + 1}_{side}"
            exposure[name + "_strike"] = wall.strike if wall else None
            exposure[name + "_gex"] = getattr(wall, side) if wall else None
    return strikes, exposure


def save_snapshot(path, pair, exposure):
    row = {"pair": pair, **exposure}
    with path.open("a", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=row)
        if stream.tell() == 0:
            writer.writeheader()
        writer.writerow(row)


class HourlyOptionLevels:
    def __init__(self, session, path, pair):
        self.session = session
        self.path = path
        self.pair = pair
        self.hour = None
        self.strikes = ()

    def current(self):
        hour = int(time.time() // 3600)
        if hour != self.hour:
            strikes, exposure = levels(self.session)
            save_snapshot(self.path, self.pair, exposure)
            self.strikes = strikes
            self.hour = hour
        return self.strikes
