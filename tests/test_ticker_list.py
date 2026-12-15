import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from poopec_2.cli import configured_pairs, main


class TickerListTest(unittest.TestCase):
    def test_service_evaluates_each_pair_with_its_wallet_share(self):
        with tempfile.TemporaryDirectory() as state, patch.dict(os.environ, {
            "POOPEC_EXECUTION_PAIRS": "dogeusdt, SOLUSDT",
            "BYBIT_API_KEY": "test", "BYBIT_API_SECRET": "test",
            "POOPEC_STOP_PCT": "1", "POOPEC_TARGET_PCT": "2",
            "XDG_STATE_HOME": state,
        }), patch.object(sys, "argv", ["poopec_2", "trade"]), patch(
            "poopec_2.cli.trade_cycle", return_value={}
        ) as cycle, patch("poopec_2.cli.BybitLiveClient") as factory, patch("poopec_2.cli.sampling"), redirect_stdout(StringIO()):
            client = factory.return_value
            client.wallet_balance.return_value = Decimal(1000)
            main()
            configs = [call.args[1] for call in cycle.call_args_list]
            self.assertEqual([c.execution_pair for c in configs], ["DOGEUSDT", "SOLUSDT"])
            self.assertEqual([c.allocation(client) for c in configs], [450, 450])
            root = Path(state) / "poopec_2"
            self.assertEqual(list(root.rglob("*.sqlite*")), [root / "poopec_2.sqlite3"])
            with sqlite3.connect(root / "poopec_2.sqlite3") as db:
                self.assertEqual(set(db.execute("SELECT pair FROM config")), {("DOGEUSDT",), ("SOLUSDT",)})
            self.assertEqual(cycle.call_args_list[0].kwargs["shared"], cycle.call_args_list[1].kwargs["shared"])

    def test_reject_duplicate_or_empty_allocation_slots(self):
        for value in ("DOGEUSDT,dogeusdt", "DOGEUSDT,", ""):
            with patch.dict(os.environ, {"POOPEC_EXECUTION_PAIRS": value}), self.assertRaises(ValueError):
                configured_pairs(None)
