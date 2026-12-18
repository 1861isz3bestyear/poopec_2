import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime
from dataclasses import asdict
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from poopec_2.cli import configured_pairs, main
from poopec_2.signals import Signals


class TickerListTest(unittest.TestCase):
    def test_service_evaluates_each_pair_with_its_wallet_share(self):
        now = datetime.now(UTC)
        neutral = asdict(Signals(now, 0, False)) | {"side": None, "order_id": None}
        records = [neutral, {"status": "entry cooldown"}, {"status": "paused", "reason": "timeout"},
                   neutral | {"side": "Buy", "order_id": "demo-order"}, neutral]
        with tempfile.TemporaryDirectory() as state, patch.dict(os.environ, {
            "BYBIT_API_KEY": "test", "BYBIT_API_SECRET": "test",
            "POOPEC_STOP_PCT": "1", "POOPEC_TARGET_PCT": "2",
            "XDG_STATE_HOME": state,
        }, clear=True), patch.object(sys, "argv", ["poopec_2", "trade"]), patch(
            "poopec_2.cli.trade_cycle", side_effect=records
        ) as cycle, patch("poopec_2.cli.BybitLiveClient") as factory, redirect_stdout(StringIO()) as output:
            client = factory.return_value
            client.wallet_balance.return_value = Decimal(1000)
            client.linear_perpetual.side_effect = lambda pair: {"symbol": pair}
            client.open_order_symbols.return_value = {"ETHUSDT", "UNLISTEDUSDT"}
            main()
            report = json.loads(output.getvalue())
            self.assertEqual(output.getvalue().count('"retest"'), 1)
            self.assertEqual(report["oscillators"]["retest"], False)
            self.assertEqual(report["tickers_with_open_orders"], ["ETHUSDT"])
            client.open_order_symbols.assert_called_once_with("USDT")
            self.assertEqual(report["tickers"], {
                "BTCUSDT": {"status": "waiting for signal"}, "ETHUSDT": records[1],
                "DOGEUSDT": records[2], "SOLUSDT": {"status": "order submitted",
                "side": "Buy", "order_id": "demo-order"}, "XRPUSDT": {"status": "waiting for signal"},
            })
            configs = [call.args[1] for call in cycle.call_args_list]
            expected = ["BTCUSDT", "ETHUSDT", "DOGEUSDT", "SOLUSDT", "XRPUSDT"]
            self.assertEqual([c.execution_pair for c in configs], expected)
            self.assertEqual([c.args[0] for c in client.linear_perpetual.call_args_list], expected)
            self.assertEqual([c.allocation(client) for c in configs], [180] * 5)
            root = Path(state) / "poopec_2"
            self.assertEqual(list(root.rglob("*.sqlite*")), [root / "poopec_2.sqlite3"])
            with sqlite3.connect(root / "poopec_2.sqlite3") as db:
                self.assertEqual(set(db.execute("SELECT pair FROM config")), {(pair,) for pair in expected})
            self.assertEqual(len({c.kwargs["shared"] for c in cycle.call_args_list}), 1)

    def test_single_idle_pair_reports_orders_from_reconciliation(self):
        now = datetime.now(UTC)
        with tempfile.TemporaryDirectory() as state, patch.dict(os.environ, {
            "BYBIT_API_KEY": "test", "BYBIT_API_SECRET": "test",
            "POOPEC_STOP_PCT": "1", "POOPEC_TARGET_PCT": "2",
            "POOPEC_EXECUTION_PAIRS": "BTCUSDT", "XDG_STATE_HOME": state,
        }, clear=True), patch.object(sys, "argv", ["poopec_2", "trade"]), patch(
            "poopec_2.cli.cached_snapshot", return_value=Signals(now, 0, False)
        ), patch("poopec_2.cli.BybitLiveClient") as factory, redirect_stdout(StringIO()) as output:
            client = factory.return_value
            client.linear_perpetual.return_value = {"symbol": "BTCUSDT"}
            client.position.return_value = None
            client.has_open_orders.return_value = False
            main()
            self.assertEqual(json.loads(output.getvalue())["tickers_with_open_orders"], [])
            client.has_open_orders.assert_called_once_with("BTCUSDT")
            client.open_order_symbols.assert_not_called()

    def test_reject_duplicate_or_empty_allocation_slots(self):
        for value in ("DOGEUSDT,dogeusdt", "DOGEUSDT,", ""):
            with patch.dict(os.environ, {"POOPEC_EXECUTION_PAIRS": value}), self.assertRaises(ValueError):
                configured_pairs(None)
