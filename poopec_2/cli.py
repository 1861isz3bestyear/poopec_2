"""Observe the oscillators or execute protected live orders."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import ExitStack, closing
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from pathlib import Path

import requests

from .client import BybitLiveClient, OrderPermissionDenied, PendingEntry
from .fan import fan_confirmation
from .gex import levels, reconcile_levels, save_snapshot
from .journal import Journal, trading_journal
from .state import connect, state_root
from .protection import exits, positive, reconcile
from .signals import Signals, rsi_confirmation, snapshot


POLL_SECONDS = 60
DEFAULT_PAIRS = "BTCUSDT,ETHUSDT,DOGEUSDT,SOLUSDT,XRPUSDT"
DEFAULT_PAIR = DEFAULT_PAIRS.split(",")[0]


@dataclass(frozen=True)
class OrderSettings:
    stop_pct: Decimal
    target_pct: Decimal
    # Retained in the settings fingerprint to reopen pre-upgrade journals.
    capital_cap: Decimal = Decimal(10000)
    minimum_notional: Decimal = Decimal(5)

    execution_pair: str = DEFAULT_PAIR

    trailing_pct: Decimal = Decimal(0)
    allow_reentry: bool = True
    allowed_side: str = "Both"

    ticker_count: int = 1
    entry_gap_seconds: int = 300

    def allocation(self, client):
        balance = client.wallet_balance(self.execution_pair[-4:])
        if not balance.is_finite() or balance <= 0:
            raise ValueError(f"No positive {self.execution_pair[-4:]} wallet balance")
        return balance * Decimal("0.9") / self.ticker_count

    @classmethod
    def load(cls, pair=None, ticker_count=1):
        values = [
            Decimal(os.environ[name])
            for name in ("POOPEC_STOP_PCT", "POOPEC_TARGET_PCT")
        ]
        if not all(v.is_finite() and v > 0 for v in values) or max(values) >= 100:
            raise ValueError("Use positive exit percentages below 100")
        pair = pair or os.getenv("POOPEC_EXECUTION_PAIR", DEFAULT_PAIR).strip().upper()
        cap = Decimal(os.getenv(f"POOPEC_INITIAL_{pair[-4:]}", os.getenv("POOPEC_INITIAL_CAPITAL", "10000")))
        minimum = Decimal(os.getenv("POOPEC_MINIMUM_ORDER_SIZE", "5"))
        if not all(v.is_finite() and v > 0 for v in (cap, minimum)):
            raise ValueError(
                "Capital and minimum order size must be positive settlement-currency amounts"
            )
        validate_pair(pair)
        trailing = Decimal(os.getenv("POOPEC_TRAILING_STOP_PCT", "0"))
        reentry = os.getenv("POOPEC_ALLOW_IMMEDIATE_REENTRY", "true").lower()
        allowed_side = os.getenv("POOPEC_OPEN_POSITION_SIDE", "Both")
        if not trailing.is_finite() or not 0 <= trailing < 100:
            raise ValueError(
                "Trailing stop must be between zero and 100 percent, exclusive of 100"
            )
        if reentry not in {"true", "false"} or allowed_side not in {
            "Long",
            "Short",
            "Both",
        }:
            raise ValueError("Invalid reentry or position side setting")
        gap = int(os.getenv("POOPEC_ENTRY_GAP_SECONDS", "300"))
        if gap < 0:
            raise ValueError("POOPEC_ENTRY_GAP_SECONDS must be nonnegative")
        return cls(
            entry_gap_seconds=gap,
            *values,
            trailing_pct=trailing,
            allow_reentry=reentry == "true",
            allowed_side=allowed_side,
            capital_cap=cap,
            minimum_notional=minimum,
            execution_pair=pair,
            ticker_count=ticker_count,
        )


def execute(client, signals, settings, journal, info, min_confirmations=3, rsi_min=35, rsi_max=65, fan_status=None):
    candle = signals.sample.isoformat()
    symbol = info["symbol"]
    if journal.processed(candle):
        return None
    side = signals.side(datetime.now(UTC), min_confirmations, rsi_min, rsi_max)
    if not side or settings.allowed_side not in {
        "Both",
        "Long" if side == "Buy" else "Short",
    }:
        return None
    prefix = {"BTCUSDT": "poopec_2", "BTCUSDC": "poopec_2-usdc", "DOGEUSDT": "poopec_2-doge", "DOGEUSDC": "poopec_2-doge-usdc"}.get(settings.execution_pair)
    if prefix is None:
        prefix = "p2-" + hashlib.sha256(settings.execution_pair.encode()).hexdigest()[:16]
    link = f"{prefix}-{int(signals.sample.timestamp())}"
    if client.order_by_link(symbol, link):
        journal.record(candle, signals, symbol)
        return None
    lot = info["lotSizeFilter"]
    price = positive(client.last_price(symbol))
    allocation = settings.allocation(client)
    step = positive(lot["qtyStep"])
    qty = (allocation / price / step).to_integral_value(rounding=ROUND_DOWN) * step
    if (
        qty < Decimal(lot["minOrderQty"])
        or ("maxMktOrderQty" in lot and qty > Decimal(lot["maxMktOrderQty"]))
        or qty * price
        < max(settings.minimum_notional, Decimal(lot.get("minNotionalValue", "0.01")))
    ):
        raise ValueError(
            "Deposit-based order size is outside configured or exchange limits"
        )
    stop, target = exits(
        price, positive(info["priceFilter"]["tickSize"]), side, settings
    )
    if client.position(symbol) or client.has_open_orders(symbol):
        raise RuntimeError("Position or outstanding order blocks entry")
    if signals.side(datetime.now(UTC), min_confirmations, rsi_min, rsi_max) != side:
        return None
    confirmation = fan_confirmation(settings.execution_pair, price, target)
    if confirmation is not None and fan_status is not None:
        fan_status["fan_confirm"] = confirmation
    if confirmation is False:
        return None
    entry = PendingEntry(side=side, quantity=qty, stop=stop, target=target, link=link)
    if not journal.record(candle, signals, symbol, entry, settings.entry_gap_seconds):
        return None
    try:
        return client.tunnel_market_order(entry, symbol=symbol)
    except OrderPermissionDenied:
        journal.transition(candle, "skipped")
        raise


def trade_cycle(client, settings, journal, session, min_confirmations=3, shared=None,
                z_border=1.5, rsi_period=14, rsi_min=35, rsi_max=65, info=None, history=None):
    if info is None:
        info = client.linear_perpetual(settings.execution_pair)
    status = reconcile(client, journal, settings, info)
    if status:
        return {"status": status}
    if not settings.allow_reentry and journal.entered():
        return {"status": "reentry disabled", "confirmed_flat": True}
    if journal.cooling_down(settings.entry_gap_seconds):
        return {"status": "entry cooldown", "confirmed_flat": True}
    signals = cached_snapshot(shared, session, z_border, rsi_period, history) if shared else snapshot(session, z_border, rsi_period)
    fan_status = {}
    order_id = execute(client, signals, settings, journal, info, min_confirmations, rsi_min, rsi_max, fan_status)
    side = signals.side(datetime.now(UTC), min_confirmations, rsi_min, rsi_max)
    return asdict(signals) | fan_status | {
        "side": side,
        "order_id": order_id,
        "confirmed_flat": order_id is None and side is None,
    }


def read_snapshot(path):
    data = json.loads(path.read_text())
    data["sample"] = datetime.fromisoformat(data["sample"])
    return Signals(**data)


def publish_snapshot(path, signals):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(asdict(signals), default=str))
    temporary.replace(path)


def cached_snapshot(path, session, z_border=1.5, rsi_period=14, history=None):
    # Reuse fresh BTC observations during the active position polling loop.
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        now = datetime.now(UTC)
        try:
            age = now.timestamp() - path.stat().st_mtime
            if 0 <= age < 300:
                signals = read_snapshot(path)
                if signals.z_border == z_border and signals.sample <= now < signals.sample + timedelta(minutes=5):
                    complete = None not in (signals.loan_z, signals.retest, signals.price_rsi)
                    if complete or age < POLL_SECONDS:
                        return signals
        except FileNotFoundError:
            pass
        signals = snapshot(session, z_border, rsi_period, history=history)
        publish_snapshot(path, signals)
        return signals


def validate_pair(pair):
    if not re.fullmatch(r"[A-Z0-9]+(?:USDT|USDC)", pair):
        raise ValueError("Choose a linear perpetual quoted in USDT or USDC")


def configured_pairs(override):
    listed = os.getenv("POOPEC_EXECUTION_PAIRS")
    raw = listed if listed is not None else (override or os.getenv("POOPEC_EXECUTION_PAIR", DEFAULT_PAIRS))
    pairs = [value.strip().upper() for value in raw.split(",")]
    for pair in pairs:
        validate_pair(pair)
    if len(set(pairs)) != len(pairs):
        raise ValueError("Duplicate execution ticker")
    if override and override not in pairs:
        raise ValueError("--pair must be in POOPEC_EXECUTION_PAIRS")
    return pairs


def open_journals(stack, root, client, settings):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = stack.enter_context((root / "portfolio.lock").open("a"))
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    fingerprints = {}
    for pair, config in settings.items():
        fields = asdict(config)
        del fields["ticker_count"], fields["entry_gap_seconds"]
        data = json.dumps([client.api_key, fields], sort_keys=True, default=str)
        fingerprints[pair] = hashlib.sha256(data.encode()).hexdigest()

    with closing(connect(root)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS imported_journals (path TEXT PRIMARY KEY)")
        for path in [root / "trades.sqlite", *root.glob("*/trades.sqlite")]:
            relative = str(path.relative_to(root))
            if not path.exists() or db.execute(
                "SELECT 1 FROM imported_journals WHERE path=?", (relative,)
            ).fetchone():
                continue
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as old:
                key, = old.execute("SELECT fingerprint FROM config").fetchone()
                pair = path.parent.name
                if path.parent == root:
                    pair = next((p for p, value in fingerprints.items() if value == key), None)
                    if pair is None:
                        raise ValueError("Existing single-ticker journal does not match configured account and tickers")
                Journal(db, key, pair)
                with db:
                    db.executemany("INSERT INTO decisions VALUES (?,?,?,?,?,?)",
                                   ((pair, *row) for row in old.execute(
                                       "SELECT candle,signal,symbol,intent,phase FROM decisions")))
                    db.execute("INSERT INTO imported_journals VALUES (?)", (relative,))
        journals = {pair: stack.enter_context(trading_journal(root, key, pair))
                    for pair, key in fingerprints.items()}
        for pair, in db.execute("SELECT DISTINCT pair FROM decisions WHERE phase IN ('pending','owned')"):
            if pair not in settings:
                raise ValueError(f"Restore {pair} to reconcile its active journal")
    return journals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["observe", "account", "trade"])
    parser.add_argument("--loop", action="store_true", help="repeat evaluations")
    parser.add_argument("--pair", type=str.upper, help="evaluate one ticker")
    parser.add_argument("--z", type=float, default=os.getenv("POOPEC_Z", "1.5"), help="positive margin-loan z-score border")
    parser.add_argument("--min-confirmations", type=int, choices=(3,),
                        default=os.getenv("POOPEC_MIN_CONFIRMATIONS", "3"),
                        help="require all three BTC oscillators")
    parser.add_argument("--rsi-period", type=int, default=os.getenv("POOPEC_RSI_PERIOD", "14"))
    parser.add_argument("--rsi-min", type=float, default=os.getenv("POOPEC_RSI_MIN", "35"))
    parser.add_argument("--rsi-max", type=float, default=os.getenv("POOPEC_RSI_MAX", "65"))
    parser.add_argument("--environment", choices=("demo", "mainnet"),
                        default=os.getenv("POOPEC_BYBIT_ENVIRONMENT", "demo"),
                        help="Bybit execution account (default: demo)")
    args = parser.parse_args()
    if args.environment not in ("demo", "mainnet"):
        parser.error("POOPEC_BYBIT_ENVIRONMENT must be demo or mainnet")
    if not 0 <= args.rsi_min < args.rsi_max <= 100:
        parser.error("RSI borders must satisfy 0 <= min < max <= 100")
    if not 1 <= args.rsi_period <= 999:
        parser.error("--rsi-period must be between 1 and 999")
    if args.min_confirmations != 3:
        parser.error("POOPEC_MIN_CONFIRMATIONS must be 3")
    if args.z != 1.5:
        parser.error("--z must be 1.5")
    try:
        pairs = configured_pairs(args.pair)
    except ValueError as exc:
        parser.error(str(exc))
    selected = [args.pair] if args.pair else pairs
    root = state_root()
    snapshot_path = root / f"snapshot-loan-retest-rsi-{args.rsi_period}.json"
    with ExitStack() as stack:
        session = stack.enter_context(requests.Session())
        if args.command in {"account", "trade"}:
            key, secret = os.environ["BYBIT_API_KEY"], os.environ["BYBIT_API_SECRET"]
            if args.environment == "mainnet":
                client = BybitLiveClient(key, secret, base_url="https://api.bybit.com",
                                         environment_name="Bybit mainnet")
                root = root / "mainnet"
            else:
                client = BybitLiveClient(key, secret)
            stack.callback(client.session.close)
        if args.command == "account":
            for pair in selected:
                symbol = client.linear_perpetual(pair)["symbol"]
                print(json.dumps({"pair": pair, "symbol": symbol, "settlement": pair[-4:],
                                  "wallet_balance": str(client.wallet_balance(pair[-4:])),
                                  "position_open": bool(client.position(symbol)),
                                  "orders_open": client.has_open_orders(symbol)}))
            return
        if args.command == "trade":
            settings = {p: OrderSettings.load(p, len(pairs)) for p in pairs}
            journals = open_journals(stack, root, client, settings)
            instruments = {pair: client.linear_perpetual(pair) for pair in selected}
            refreshed = dict.fromkeys(selected, time.monotonic())
        else:
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
        gex_pair = os.getenv("POOPEC_GEX_PAIR", "").strip().upper()
        if gex_pair and gex_pair not in {"BTCUSDT", "BTCUSDC"}:
            parser.error("POOPEC_GEX_PAIR must be BTCUSDT or BTCUSDC")
        gex_hour = None
        history = []
        due = dict.fromkeys(selected, 0.0)
        ticker_statuses = {}
        latest_oscillators = None
        next_report = 0.0
        while True:
            status_changed = False
            flat_pairs = set()
            for pair in selected:
                if time.monotonic() < due[pair]:
                    continue
                try:
                    if args.command == "trade":
                        journal = journals[pair]
                        if time.monotonic() - refreshed[pair] >= 3600:
                            instruments[pair] = client.linear_perpetual(pair)
                            refreshed[pair] = time.monotonic()
                        if pair == gex_pair:
                            hour = int(time.time() // 3600)
                            if hour != gex_hour:
                                tick = positive(instruments[pair]["priceFilter"]["tickSize"])
                                prices, exposure = levels(session, tick)
                                save_snapshot(root / "gex_history.csv", pair, prices, exposure)
                                gex_hour = hour
                            active = journal.active() is not None
                            blocked = (active or journal.cooling_down(settings[pair].entry_gap_seconds)
                                       or (not settings[pair].allow_reentry and journal.entered()))
                            fan_status = {}
                            status = reconcile_levels(client, instruments[pair], settings[pair],
                                                      prices, hour, blocked, fan_status)
                            if active:
                                status = reconcile(client, journal, settings[pair], instruments[pair])
                            record = {"status": status, "levels": prices, **fan_status, **exposure}
                        else:
                            record = trade_cycle(client, settings[pair], journal, session,
                                                 min_confirmations=args.min_confirmations,
                                                 rsi_min=args.rsi_min, rsi_max=args.rsi_max,
                                                 shared=snapshot_path, z_border=args.z, rsi_period=args.rsi_period,
                                                 info=instruments[pair], history=history)
                    else:
                        signals = cached_snapshot(snapshot_path, session, args.z, args.rsi_period, history)
                        record = asdict(signals) | {"side": signals.side(datetime.now(UTC), args.min_confirmations,
                                                                        args.rsi_min, args.rsi_max)}
                except (RuntimeError, ValueError, TypeError, KeyError, ArithmeticError,
                        OSError, sqlite3.Error, requests.RequestException) as exc:
                    if not args.loop:
                        raise
                    record = {"status": "paused", "reason": str(exc)}
                if record.pop("confirmed_flat", False):
                    flat_pairs.add(pair)
                if "sample" in record:
                    latest_oscillators = {key: record[key] for key in Signals.__dataclass_fields__}
                    side = record["side"]
                    if record.get("order_id"):
                        ticker = {"status": "order submitted", "side": side, "order_id": record["order_id"]}
                    elif side is None:
                        ticker = {"status": "waiting for signal"}
                    elif args.command == "observe":
                        ticker = {"status": "signal", "side": side}
                    else:
                        ticker = {"status": "entry skipped", "side": side}
                    if "fan_confirm" in record:
                        ticker["fan_confirm"] = record["fan_confirm"]
                else:
                    ticker = record
                if ticker_statuses.get(pair) != ticker:
                    status_changed = True
                ticker_statuses[pair] = ticker
                due[pair] = time.monotonic() + POLL_SECONDS
            if status_changed or time.monotonic() >= next_report:
                report = {}
                if latest_oscillators is None:
                    try:
                        latest_oscillators = asdict(cached_snapshot(
                            snapshot_path, session, args.z, args.rsi_period, history))
                    except (RuntimeError, ValueError, TypeError, KeyError, ArithmeticError,
                            OSError, sqlite3.Error, requests.RequestException) as exc:
                        report["oscillator_error"] = str(exc)
                values = latest_oscillators or {}
                report["oscillators"] = {
                    "sample": values.get("sample"),
                    "margin_loan_z": values.get("loan_z"),
                    "retest": values.get("retest"),
                    "price_rsi": values.get("price_rsi"),
                    "price_rsi_confirm": rsi_confirmation(values.get("price_rsi"), args.rsi_min, args.rsi_max),
                }
                report["tickers"] = ticker_statuses
                if args.command == "trade":
                    open_symbols = set()
                    try:
                        for settlement in sorted({pair[-4:] for pair in selected if pair not in flat_pairs}):
                            open_symbols.update(client.open_order_symbols(settlement))
                        report["tickers_with_open_orders"] = [
                            pair for pair in selected if instruments[pair]["symbol"] in open_symbols]
                    except (RuntimeError, ValueError, TypeError, KeyError, OSError) as exc:
                        report["tickers_with_open_orders"] = None
                        report["open_orders_error"] = str(exc)
                print(json.dumps(report, default=str), flush=True)
                latest_oscillators = None
                next_report = time.monotonic() + POLL_SECONDS
            if not args.loop:
                return
            time.sleep(max(0, min(due.values()) - time.monotonic()))
