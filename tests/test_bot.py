import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock, patch

from poopec_2.bitget import Growth
from poopec_2.cli import OrderSettings, execute
from poopec_2.client import BybitLiveClient
from poopec_2.journal import Journal
from poopec_2.signals import ConfirmationRule, Signals, snapshot


class OscillatorTest(TestCase):
    def test_public_inputs_and_missing_hour(self):
        now = datetime.now(UTC)
        hour = now.replace(minute=0, second=0, microsecond=0)
        sample = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)

        session = Mock()
        points = tuple(Growth(timestamp=hour - timedelta(hours=23-i),
                              growth=1 if i == 23 else -1) for i in range(24))
        bars = [(int(sample.timestamp()*1000) - 300000*i, i) for i in reversed(range(1, 21))]
        with (patch("poopec_2.signals.fetch_growth", return_value=points) as growth,
              patch("poopec_2.signals.candles", return_value=bars),
              patch("poopec_2.signals.book_reading", return_value=(sample, 0.5, 80))):
            signals = snapshot(session)
            self.assertAlmostEqual(signals.loan_z, 10**0.5)
            self.assertEqual(signals.rsi, 0)
            self.assertAlmostEqual(signals.book_imbalance, 0.5)
            self.assertEqual(signals.side(now), "Buy")
            growth.return_value = points[:7] + points[8:]
            self.assertIsNone(snapshot(session).loan_z)

    def test_strict_custom_border(self):
        now = datetime.now(UTC)
        for z, side in ((-2.01, "Sell"), (-2, None), (2, None), (2.01, "Buy")):
            signal = Signals(now, now, z, 50, None, 2)
            self.assertEqual(signal.side(now, ConfirmationRule.FLOW), side)

    def test_protected_sell_and_duplicate(self):
        now = datetime.now(UTC)
        signals = Signals(now, now, -2, 25, 70)
        client = Mock()
        client.position.return_value = None
        client.has_open_orders.return_value = False
        client.order_by_link.return_value = None
        client.last_price.return_value = Decimal(100000)
        client.linear_perpetual.return_value = {
            "symbol": "BTCPERP",
            "priceFilter": {"tickSize": "0.1"},
            "lotSizeFilter": {
                "minOrderQty": "0.001",
                "maxMktOrderQty": "10",
                "qtyStep": "0.001",
                "minNotionalValue": "5",
            },
        }
        settings = OrderSettings(Decimal(1), Decimal(2), capital_cap=Decimal(1000), execution_pair="BTCUSDC")
        client.wallet_balance.return_value = Decimal(999)

        def fresh_journal():
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            return Journal(db, "test")

        journal = fresh_journal()
        info = client.linear_perpetual.return_value
        neutral = Signals(now, now, 0, 50, 70)
        self.assertIsNone(execute(client, neutral, settings, journal, info))
        client.tunnel_market_order.assert_not_called()
        execute(client, signals, settings, journal, info)
        self.assertIsNone(execute(client, signals, settings, journal, info))
        client.tunnel_market_order.assert_called_once()
        entry = client.tunnel_market_order.call_args.args[0]
        self.assertEqual(
            (entry.side, entry.stop, entry.target), ("Sell", 101000, 98000)
        )
        for method in (
            client.position,
            client.has_open_orders,
            client.last_price,
        ):
            method.assert_called_once_with("BTCPERP")
        self.assertEqual(client.order_by_link.call_args.args[0], "BTCPERP")
        self.assertEqual(
            client.tunnel_market_order.call_args.kwargs["symbol"], "BTCPERP"
        )
        self.assertEqual(entry.quantity, Decimal("0.008"))
        client.wallet_balance.assert_called_once_with("USDC")
        client.wallet_balance.return_value = Decimal(20000)
        execute(
            client,
            signals,
            settings,
            fresh_journal(),
            info,
        )
        self.assertEqual(
            client.tunnel_market_order.call_args.args[0].quantity, Decimal("0.180")
        )
        client.tunnel_market_order.reset_mock()
        client.wallet_balance.return_value = Decimal(10)
        with self.assertRaisesRegex(ValueError, "Deposit-based"):
            execute(
                client,
                signals,
                settings,
                fresh_journal(),
                info,
            )
        client.order_by_link.return_value = {"orderId": "accepted"}
        self.assertIsNone(
            execute(
                client,
                signals,
                settings,
                fresh_journal(),
                info,
            )
        )
        client.tunnel_market_order.assert_not_called()

    def test_book_freshness_boundary(self):
        now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
        for rule in ConfirmationRule:
            for age, expected in ((600, "Buy"), (600.001, None), (-0.001, None)):
                with self.subTest(rule=rule, age=age):
                    book_time = now - timedelta(seconds=age)
                    signals = Signals(now, book_time, 2, 75, 30)
                    self.assertEqual(signals.side(now, rule), expected)

    def test_total_settlement_wallet_includes_committed_funds(self):
        client = BybitLiveClient("", "")
        balances = {"list": [{"totalAvailableBalance": "75", "coin": [
            {"coin": "USDT", "walletBalance": "8000"},
            {"coin": "USDC", "walletBalance": "1200", "locked": "500", "equity": "1250"},
        ]}]}
        settings = OrderSettings(Decimal(1), Decimal(2), execution_pair="DOGEUSDC")
        with patch.object(client, "_request", return_value=balances) as request:
            self.assertEqual(settings.allocation(client), Decimal(1080))
            request.assert_called_once_with("GET", "/v5/account/wallet-balance",
                                            {"accountType": "UNIFIED", "coin": "USDC"})

    def test_execution_pair_config_and_contract_selection(self):
        client = BybitLiveClient("", "")
        rows = [
            {
                "symbol": symbol,
                "baseCoin": "BTC",
                "quoteCoin": coin,
                "settleCoin": coin,
                "contractType": "LinearPerpetual",
                "status": "Trading",
            }
            for symbol, coin in (("BTCPERP", "USDC"), ("BTCUSDT", "USDT"))
        ]
        rows.append(rows[0] | {"symbol": "dated", "contractType": "LinearFutures"})
        rows.append(rows[1] | {"symbol": "DOGEUSDT", "baseCoin": "DOGE"})
        rows.append(rows[0] | {"symbol": "DOGEPERP", "baseCoin": "DOGE"})
        for pair, expected in (("DOGEUSDC", "DOGEPERP"), ("BTCUSDC", "BTCPERP"), ("BTCUSDT", "BTCUSDT"), ("DOGEUSDT", "DOGEUSDT")):
            with patch.dict(
                "os.environ",
                {
                    "POOPEC_EXECUTION_PAIR": pair,
                    "POOPEC_STOP_PCT": "1",
                    "POOPEC_TARGET_PCT": "2",
                },
                clear=True,
            ):
                settings = OrderSettings.load()
            with patch.object(client, "_request", return_value={"list": rows}):
                self.assertEqual(
                    client.linear_perpetual(settings.execution_pair)["symbol"], expected
                )

    def test_four_pairs_read_one_snapshot_and_size_by_settlement(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from poopec_2.cli import publish_snapshot, trade_cycle

        directory = Path(self.enterContext(TemporaryDirectory()))
        shared = directory / "snapshot.json"
        now = datetime.now(UTC)
        client = Mock()
        client.position.return_value = None
        client.has_open_orders.return_value = False
        client.order_by_link.return_value = None
        client.wallet_balance.side_effect = {"USDT": Decimal(3000), "USDC": Decimal(4000)}.__getitem__
        client.last_price.return_value = Decimal(1)
        client.linear_perpetual.side_effect = lambda pair: {
            "symbol": pair,
            "priceFilter": {"tickSize": "0.001"},
            "lotSizeFilter": {"minOrderQty": "1", "qtyStep": "1"},
        }
        scenarios = (
            (None, 75, 50, "Buy", None),
            (None, 25, 70, "Sell", "Sell"),
            (None, 75, 30, "Buy", "Buy"),
            (None, 25, 30, "Sell", None),
            (None, 50, 30, None, None),
            (2, 50, 50, "Buy", None),
            (0, 25, 70, "Sell", "Sell"),
            (-2, 75, 30, None, None),
            (2, 25, 70, None, None),
            (2, 75, 70, "Buy", None),
            (2, 75, 30, "Buy", "Buy"),
            (0, 50, 30, None, None),
        )
        with patch("poopec_2.cli.snapshot") as collect:
            for loan, book, rsi, usdt, usdc in scenarios:
                publish_snapshot(shared, Signals(now, now, loan, book, rsi))
                for pair in ("BTCUSDT", "DOGEUSDT", "BTCUSDC", "DOGEUSDC"):
                    with self.subTest(pair=pair, loan=loan, book=book, rsi=rsi):
                        with patch.dict("os.environ", {
                            "POOPEC_STOP_PCT": "1", "POOPEC_TARGET_PCT": "2",
                            "POOPEC_INITIAL_USDT": "1000", "POOPEC_INITIAL_USDC": "2000",
                        }):
                            settings = OrderSettings.load(pair)
                        db = sqlite3.connect(":memory:")
                        self.addCleanup(db.close)
                        client.tunnel_market_order.reset_mock()
                        record = trade_cycle(client, settings, Journal(db, pair), None, shared=shared)
                        expected = usdt if pair.endswith("USDT") else usdc
                        self.assertEqual(record["side"], expected)
                        if expected:
                            entry = client.tunnel_market_order.call_args.args[0]
                            self.assertEqual(entry.quantity, 2700 if pair.endswith("USDT") else 3600)
                            client.wallet_balance.assert_called_with(pair[-4:])
                        else:
                            client.tunnel_market_order.assert_not_called()
            collect.assert_not_called()
