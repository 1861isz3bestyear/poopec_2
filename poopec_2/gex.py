"""Reconcile resting BTC entries against the hourly Deribit option walls."""

import csv
import hashlib
import math
from decimal import ROUND_DOWN, ROUND_UP, Decimal

from .fan import fan_confirmation
from .client import PendingEntry
from .gex_calculator.deribit import fetch_snapshot
from .gex_calculator.model import ranked_walls, strike_exposures
from .protection import exits, positive


PREFIX = "p2-gex-"


def levels(session, tick):
    snapshot = fetch_snapshot(session, asset="BTC").snapshot
    exposures = strike_exposures(snapshot)
    walls = ranked_walls(exposures, spot=snapshot.spot)
    prices = {}
    for side, candidates, direction, rounding in (
        ("Sell", walls.calls, 1, ROUND_UP), ("Buy", walls.puts, -1, ROUND_DOWN)
    ):
        strikes = [row.strike for row in candidates if direction * (row.strike - snapshot.spot) > 0]
        if strikes:
            strike = min(strikes, key=lambda value: abs(value - snapshot.spot))
            offset = Decimal(str(strike)) - direction * 100
            price = (offset / tick).to_integral_value(rounding=rounding) * tick
            if price > 0 and direction * (price - Decimal(str(snapshot.spot))) > 0:
                prices[side] = price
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
    return prices, exposure


def save_snapshot(path, pair, prices, exposure):
    row = {"pair": pair, **exposure, "buy_level": prices.get("Buy"), "sell_level": prices.get("Sell")}
    with path.open("a", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=row)
        if stream.tell() == 0:
            writer.writeheader()
        writer.writerow(row)


def reconcile_levels(client, info, settings, prices, hour, blocked, fan_status=None):
    symbol = info["symbol"]
    rows = client.active_orders(symbol)
    owned = [r for r in rows if str(r.get("orderLinkId", "")).startswith(PREFIX)
             and r.get("orderType") == "Limit" and not r.get("reduceOnly")]
    if client.position(symbol):
        for row in owned:
            client.cancel_entry(symbol, row["orderId"])
        return "position open"
    if blocked or len(owned) != len(rows):
        return "entry blocked"
    resting_sides = {row["side"] for row in owned}
    missing = {s: p for s, p in prices.items() if s not in resting_sides}
    if missing:
        last = positive(client.last_price(symbol))
        missing = {s: p for s, p in missing.items()
                   if (s == "Buy" and p < last and settings.allowed_side != "Short")
                   or (s == "Sell" and p > last and settings.allowed_side != "Long")}
    if missing:
        allocation = settings.allocation(client)
        lot = info["lotSizeFilter"]
        step = positive(lot["qtyStep"])
        tick = positive(info["priceFilter"]["tickSize"])
        for side, price in missing.items():
            token = hashlib.sha256(f"{symbol}/{side}/{price}/{hour}".encode()).hexdigest()[:24]
            link = PREFIX + token
            if client.order_by_link(symbol, link) or client.position(symbol):
                continue
            qty = (allocation / price / step).to_integral_value(rounding=ROUND_DOWN) * step
            if not Decimal(lot["minOrderQty"]) <= qty <= Decimal(lot["maxOrderQty"]) or (
                qty * price < max(settings.minimum_notional, Decimal(lot.get("minNotionalValue", "0")))
            ):
                raise ValueError("GEX entry size outside configured or exchange limits")
            stop, target = exits(price, tick, side, settings)
            confirmation = fan_confirmation(settings.execution_pair, last, target)
            if confirmation is not None and fan_status is not None:
                fan_status.setdefault("fan_confirm", {})[side] = confirmation
            if confirmation is False:
                continue
            client.limit_entry(symbol, PendingEntry(side=side, quantity=qty, stop=stop,
                                                    target=target, link=link), price)
    return "GEX levels reconciled"
