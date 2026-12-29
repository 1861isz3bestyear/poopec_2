import csv
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from poopec_2.cli import OrderSettings
from poopec_2.gex import levels, reconcile_levels, save_snapshot
from poopec_2.gex_calculator.model import Exposure


class GexTest(unittest.TestCase):
    def test_selects_nearest_ranked_walls(self):
        rows = (Exposure(strike=50000, call=9e6, put=0),
                Exposure(strike=48000, call=8e6, put=0),
                Exposure(strike=47000, call=1, put=0),
                Exposure(strike=45000, call=0, put=-21e6),
                Exposure(strike=44000, call=0, put=-13e6))
        with patch("poopec_2.gex.fetch_snapshot") as fetch, patch(
            "poopec_2.gex.strike_exposures", return_value=rows
        ):
            fetch.return_value.snapshot = SimpleNamespace(spot=46212.97, options=(), timestamp=datetime.now(UTC))
            prices, exposure = levels(None, Decimal("0.1"))
        self.assertEqual(prices, {"Sell": 47900, "Buy": 45100})

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gex_history.csv"
            for _ in range(2):
                save_snapshot(path, "BTCUSDT", prices, exposure)
            with path.open() as stream:
                records = list(csv.DictReader(stream))
            self.assertEqual(len(records), 2)
            self.assertEqual(records[1]["p2_call_strike"], "48000")
            self.assertEqual(Decimal(records[1]["buy_level"]), 45100)

    def test_keeps_resting_side_and_places_only_missing_side(self):
        client = Mock()
        client.position.return_value = client.order_by_link.return_value = None
        client.last_price.return_value = Decimal(46212)
        client.wallet_balance.return_value = Decimal(1000)
        buy = dict(side="Buy", price="45100", orderType="Limit",
                   orderLinkId="p2-gex-buy", orderId="buy")
        sell = buy | dict(side="Sell", price="49900", orderLinkId="p2-gex-sell", orderId="sell")
        client.active_orders.side_effect = [[buy, sell], [buy], [buy]]
        info = dict(symbol="BTCUSDT", priceFilter=dict(tickSize="0.1"),
                    lotSizeFilter=dict(qtyStep="0.001", minOrderQty="0.001", maxOrderQty="10"))
        args = (client, info, OrderSettings(Decimal(1), Decimal(2)),
                {"Buy": Decimal(45100), "Sell": Decimal(47900)}, 10, False)
        reconcile_levels(*args)
        client.cancel_entry.assert_not_called()
        client.limit_entry.assert_not_called()
        status = {}
        with patch("poopec_2.gex.fan_confirmation", return_value=False) as confirm:
            reconcile_levels(*args, fan_status=status)
        confirm.assert_called_once_with("BTCUSDT", Decimal(46212), Decimal(46942))
        self.assertEqual(status, {"fan_confirm": {"Sell": False}})
        client.limit_entry.assert_not_called()
        reconcile_levels(*args)
        _, entry, price = client.limit_entry.call_args.args
        self.assertEqual((entry.side, price), ("Sell", 47900))
