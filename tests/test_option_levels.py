import csv
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from poopec_2.cli import OrderSettings
from poopec_2.option_levels import levels, option_levels_confirm, save_snapshot
from poopec_2.gex_calculator.model import Exposure


class OptionLevelsTest(unittest.TestCase):
    def test_selects_nearest_ranked_walls(self):
        rows = (Exposure(strike=50000, call=9e6, put=0),
                Exposure(strike=48000, call=8e6, put=0),
                Exposure(strike=47000, call=1, put=0),
                Exposure(strike=45000, call=0, put=-21e6),
                Exposure(strike=44000, call=0, put=-13e6))
        with patch("poopec_2.option_levels.fetch_snapshot") as fetch, patch(
            "poopec_2.option_levels.strike_exposures", return_value=rows
        ):
            fetch.return_value.snapshot = SimpleNamespace(spot=46212.97, options=(), timestamp=datetime.now(UTC))
            prices, exposure = levels(None)
        self.assertEqual(prices, [44000, 45000, 48000, 50000])

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gex_history.csv"
            for _ in range(2):
                save_snapshot(path, "BTCUSDT", exposure)
            with path.open() as stream:
                records = list(csv.DictReader(stream))
            self.assertEqual(len(records), 2)
            self.assertEqual(records[1]["p2_call_strike"], "48000")
            self.assertEqual(Decimal(records[1]["n1_put_strike"]), 45000)

    def test_strict_boundaries_in_both_directions(self):
        for price, target in [(100, 110), (110, 100)]:
            self.assertFalse(option_levels_confirm(price, [99, 105, 111], target))
            self.assertTrue(option_levels_confirm(price, [99, 100, 110, 111], target))
