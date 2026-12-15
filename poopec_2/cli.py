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

from .book_history import sampling
from .client import BybitLiveClient, OrderPermissionDenied, PendingEntry
from .journal import Journal, trading_journal
from .state import connect, state_root
from .protection import exits, positive, reconcile
from .signals import Signals, snapshot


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


def execute(client, signals, settings, journal, info, min_confirmations=3):
    candle = signals.sample.isoformat()
    symbol = info["symbol"]
    if journal.processed(candle):
        return None
    side = signals.side(datetime.now(UTC), min_confirmations)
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
    if signals.side(datetime.now(UTC), min_confirmations) != side:
        return None
    entry = PendingEntry(side=side, quantity=qty, stop=stop, target=target, link=link)
    if not journal.record(candle, signals, symbol, entry, settings.entry_gap_seconds):
        return None
    try:
        return client.tunnel_market_order(entry, symbol=symbol)
    except OrderPermissionDenied:
        journal.transition(candle, "skipped")
        raise


def trade_cycle(client, settings, journal, session, min_confirmations=3, shared=None, z_border=1.5):
    info = client.linear_perpetual(settings.execution_pair)
    status = reconcile(client, journal, settings, info)
    if status:
        return {"status": status}
    if not settings.allow_reentry and journal.entered():
        return {"status": "reentry disabled"}
    if journal.cooling_down(settings.entry_gap_seconds):
        return {"status": "entry cooldown"}
    signals = cached_snapshot(shared, session, z_border) if shared else snapshot(session, z_border)
    order_id = execute(client, signals, settings, journal, info, min_confirmations)
    return asdict(signals) | {
        "side": signals.side(datetime.now(UTC), min_confirmations),
        "order_id": order_id,
    }


def read_snapshot(path):
    data = json.loads(path.read_text())
    for key in ("sample", "book_time"):
        data[key] = datetime.fromisoformat(data[key])
    return Signals(**data)


def publish_snapshot(path, signals):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(asdict(signals), default=str))
    temporary.replace(path)


def cached_snapshot(path, session, z_border=1.5):
    # Reuse fresh BTC observations during the active position polling loop.
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        now = datetime.now(UTC)
        try:
            age = now.timestamp() - path.stat().st_mtime
            if 0 <= age < 30:
                signals = read_snapshot(path)
                if signals.z_border == z_border and signals.sample <= now < signals.sample + timedelta(minutes=5):
                    return signals
        except FileNotFoundError:
            pass
        signals = snapshot(session, z_border)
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
    parser.add_argument("--min-confirmations", type=int, choices=(1, 2, 3),
                        default=os.getenv("POOPEC_MIN_CONFIRMATIONS", "3"),
                        help="minimum agreeing BTC oscillators (default 3)")
    args = parser.parse_args()
    if args.min_confirmations not in (1, 2, 3):
        parser.error("POOPEC_MIN_CONFIRMATIONS must be 1, 2 or 3")
    if not 0 < args.z < float("inf"):
        parser.error("--z must be finite and positive")
    try:
        pairs = configured_pairs(args.pair)
    except ValueError as exc:
        parser.error(str(exc))
    selected = [args.pair] if args.pair else pairs
    root = state_root()
    with ExitStack() as stack:
        session = stack.enter_context(requests.Session())
        if args.command in {"account", "trade"}:
            client = BybitLiveClient(os.environ["BYBIT_API_KEY"], os.environ["BYBIT_API_SECRET"])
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
            symbols = {pair: client.linear_perpetual(pair)["symbol"] for pair in selected}
        else:
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
        stack.enter_context(sampling(args.loop))
        due = dict.fromkeys(selected, 0.0)
        ticker_statuses = {}
        latest_oscillators = None
        next_report = 0.0
        while True:
            status_changed = False
            for pair in selected:
                if time.monotonic() < due[pair]:
                    continue
                delay = 30
                try:
                    if args.command == "trade":
                        journal = journals[pair]
                        record = trade_cycle(client, settings[pair], journal, session,
                                             min_confirmations=args.min_confirmations,
                                             shared=root / "snapshot-okx-live-book-rsi25.json", z_border=args.z)
                        if journal.active():
                            delay = 2
                    else:
                        signals = cached_snapshot(root / "snapshot-okx-live-book-rsi25.json", session, args.z)
                        record = asdict(signals) | {"side": signals.side(datetime.now(UTC), args.min_confirmations)}
                except (RuntimeError, ValueError, TypeError, KeyError, ArithmeticError,
                        OSError, sqlite3.Error, requests.RequestException) as exc:
                    if not args.loop:
                        raise
                    record = {"status": "paused", "reason": str(exc)}
                    delay = 2 if args.command == "trade" else 30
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
                else:
                    ticker = record
                if ticker_statuses.get(pair) != ticker:
                    status_changed = True
                ticker_statuses[pair] = ticker
                due[pair] = time.monotonic() + delay
            if status_changed or time.monotonic() >= next_report:
                report = {}
                if latest_oscillators is None:
                    try:
                        latest_oscillators = asdict(cached_snapshot(
                            root / "snapshot-okx-live-book-rsi25.json", session, args.z))
                    except (RuntimeError, ValueError, TypeError, KeyError, ArithmeticError,
                            OSError, sqlite3.Error, requests.RequestException) as exc:
                        report["oscillator_error"] = str(exc)
                values = latest_oscillators or {}
                report["oscillators"] = {
                    "sample": values.get("sample"),
                    "margin_loan_z": values.get("loan_z"),
                    "bid_ask_limit_order_imbalance": values.get("book_imbalance"),
                    "bid_ask_imbalance_rsi": values.get("book_rsi"),
                    "book_time": values.get("book_time"),
                    "spot_price_rsi": values.get("rsi"),
                }
                report["tickers"] = ticker_statuses
                if args.command == "trade":
                    open_symbols = set()
                    try:
                        for settlement in sorted({pair[-4:] for pair in selected}):
                            open_symbols.update(client.open_order_symbols(settlement))
                        report["tickers_with_open_orders"] = [
                            pair for pair in selected if symbols[pair] in open_symbols]
                    except (RuntimeError, ValueError, TypeError, KeyError, OSError) as exc:
                        report["tickers_with_open_orders"] = None
                        report["open_orders_error"] = str(exc)
                print(json.dumps(report, default=str), flush=True)
                latest_oscillators = None
                next_report = time.monotonic() + 30
            if not args.loop:
                return
            time.sleep(max(0, min(due.values()) - time.monotonic()))
