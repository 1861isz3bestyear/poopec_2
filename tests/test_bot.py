import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock, patch

from poopec_2.cli import OrderSettings, execute
from poopec_2.client import BybitLiveClient
from poopec_2.journal import Journal
from poopec_2.signals import Signals, rsi_confirmation, snapshot, spot_signals


class OscillatorTest(TestCase):
    def test_public_inputs_and_missing_five_minute_ratio(self):
        now = datetime.now(UTC)
        sample = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)

        session = Mock()
        end = int(sample.timestamp() * 1000)
        points = [[str(end - 300000*i), "1" if i == 1 else "2"] for i in range(26)]
        bars = [[str(end - 300000*i), "90", "100" if i in (1, 13) else "95",
                 "80", "90"] for i in range(1, 14)]
        loan = {"code": "0", "data": points}
        spot = {"retCode": 0, "result": {"list": bars}}
        session.get.side_effect = lambda url, **kw: Mock(json=lambda: loan if "okx" in url else spot)
        signals = snapshot(session)
        self.assertAlmostEqual(signals.loan_z, -(24**0.5))
        self.assertIsNone(signals.side(now))
        self.assertIsNone(signals.price_rsi)
        bars.extend([[str(end - 300000*i), "90", "95", "80", "90"] for i in (14, 15)])
        signals = snapshot(session)
        self.assertEqual(signals.price_rsi, 50)
        self.assertEqual(signals.side(now), "Buy")
        del bars[-2:]
        bars[1][2] = "100"
        self.assertFalse(snapshot(session).retest)
        bars.pop()
        self.assertIsNone(snapshot(session).retest)
        points.pop(7)
        self.assertIsNone(snapshot(session).loan_z)

    def test_incremental_candles_match_full_window_and_recover_missing_page(self):
        step = 300_000
        bars = [[str(i * step), "100", "120", "80", str(90 + i % 21)]
                for i in range(1004)]
        history = []
        sample = datetime.fromtimestamp(1000 * step / 1000, UTC)
        with patch("poopec_2.signals.fetch_spot_rows") as fetch:
            fetch.return_value = bars[:1000]
            spot_signals(None, sample, 14, history)
            fetch.return_value = bars[1000:1001]
            sample += timedelta(minutes=5)
            actual = spot_signals(None, sample, 14, history)
            fetch.assert_called_with(None, 1001 * step, 1)
            fetch.return_value = bars[1:1001]
            self.assertEqual(actual, spot_signals(None, sample, 14))
            fetch.side_effect = [bars[1003:], bars[4:]]
            spot_signals(None, sample + timedelta(minutes=15), 14, history)
            self.assertEqual([call.args[-1] for call in fetch.call_args_list[-2:]], [3, 1000])
            self.assertEqual(history, bars[4:])

    def test_rsi_confirmation(self):
        for value, expected in [(None, None), (35, False), (50, True), (65, False)]:
            self.assertIs(rsi_confirmation(value, 35, 65), expected)
        self.assertFalse(rsi_confirmation(50, 55, 75))

    def test_all_three_confirmations_and_strict_thresholds(self):
        now = datetime.now(UTC)
        for z, side in ((-1.51, "Buy"), (-1.5, None), (1.5, None), (1.51, "Sell"), (None, None)):
            self.assertEqual(Signals(now, z, True, price_rsi=50).side(now), side)
            for retest in (False, None):
                self.assertIsNone(Signals(now, z, retest, price_rsi=50).side(now))

    def test_price_rsi_gates_entry_in_both_directions(self):
        now = datetime.now(UTC)
        for z, side in ((-2, "Buy"), (2, "Sell")):
            for value in (None, 34, 35, 65, 66):
                signals = Signals(now, z, True, price_rsi=value)
                self.assertIsNone(signals.side(now))
            signals = Signals(now, z, True, price_rsi=70)
            self.assertEqual(signals.side(now, rsi_min=60, rsi_max=80), side)

    def test_protected_sell_and_duplicate(self):
        now = datetime.now(UTC)
        signals = Signals(now, 2, True, price_rsi=50)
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
        neutral = Signals(now, 0, True, price_rsi=50)
        self.assertIsNone(execute(client, neutral, settings, journal, info))
        client.tunnel_market_order.assert_not_called()
        levels = Mock()
        levels.current.return_value = [Decimal(99000)]
        report = {}
        self.assertIsNone(execute(client, signals, settings, journal, info,
                                  confirmations_report=report, option_levels=levels))
        self.assertEqual(report, {"option_levels_confirm": False})
        client.tunnel_market_order.assert_not_called()
        client.reset_mock()
        levels.current.return_value = [Decimal(97000)]
        execute(client, signals, settings, journal, info,
                confirmations_report=report, option_levels=levels)
        self.assertTrue(report["option_levels_confirm"])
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

    def test_sample_freshness_boundary(self):
        now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
        for age, expected in ((299.999, "Buy"), (300, None), (-0.001, None)):
            with self.subTest(age=age):
                sample = now - timedelta(seconds=age)
                signals = Signals(sample, -2, True, price_rsi=50)
                self.assertEqual(signals.side(now), expected)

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
            (-2, True, "Buy"), (2, True, "Sell"),
            (None, True, None), (2, None, None),
            (0, True, None), (-2, False, None), (2, False, None),
        )
        with patch("poopec_2.cli.snapshot") as collect:
            for loan, retest, expected in scenarios:
                publish_snapshot(shared, Signals(now, loan, retest, price_rsi=50))
                for pair in ("BTCUSDT", "DOGEUSDT", "BTCUSDC", "DOGEUSDC"):
                    with self.subTest(pair=pair, loan=loan, retest=retest):
                        with patch.dict("os.environ", {
                            "POOPEC_STOP_PCT": "1", "POOPEC_TARGET_PCT": "2",
                            "POOPEC_INITIAL_USDT": "1000", "POOPEC_INITIAL_USDC": "2000",
                        }):
                            settings = OrderSettings.load(pair)
                        db = sqlite3.connect(":memory:")
                        self.addCleanup(db.close)
                        client.tunnel_market_order.reset_mock()
                        record = trade_cycle(client, settings, Journal(db, pair), None, shared=shared)
                        self.assertEqual(record["side"], expected)
                        if expected:
                            entry = client.tunnel_market_order.call_args.args[0]
                            self.assertEqual(entry.quantity, 2700 if pair.endswith("USDT") else 3600)
                            client.wallet_balance.assert_called_with(pair[-4:])
                        else:
                            client.tunnel_market_order.assert_not_called()
            collect.assert_not_called()
