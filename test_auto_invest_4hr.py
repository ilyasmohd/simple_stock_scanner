import csv
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import auto_invest_4hr
import investment_history
import investment_portfolio
import screener_4hr
import zerodha_buy
from openpyxl import load_workbook
import pandas as pd


IST = ZoneInfo("Asia/Kolkata")


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["symbol", "status"])
        writer.writerows(rows)


class AutoInvestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.csv = self.root / "screener_4hr_2026-12-18_1315.csv"
        self.database = self.root / "orders.db"
        write_csv(self.csv, [("NSE:ABC", "BUY"), ("DEF.NS", "STRONG_BUY")])
        self.client = Mock()
        self.client.holdings.return_value = []
        self.client.positions.return_value = {"net": [], "day": []}
        self.client.orders.return_value = []
        patches = [
            patch.object(investment_history, "DATABASE_FILE", self.database),
            patch.object(auto_invest_4hr, "get_kite_client", return_value=self.client),
            patch.object(auto_invest_4hr, "get_order_variety", return_value="regular"),
            patch.object(auto_invest_4hr.time, "sleep"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def test_default_selects_scan_window_and_historical_requires_session(self):
        with patch.object(auto_invest_4hr, "AUTO_INVEST_DIR", self.root):
            parser_args = ["--dry-run"]
            with patch.object(auto_invest_4hr, "datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime(2026, 12, 18, 12, 20, tzinfo=IST)
                self.assertEqual(auto_invest_4hr.main(parser_args), 0)
                clock.now.return_value = datetime(2026, 12, 18, 15, 35, tzinfo=IST)
                self.assertEqual(auto_invest_4hr.main(parser_args), 1)
                self.assertEqual(auto_invest_4hr.main(["--date", "2026-12-18"]), 1)
                self.assertEqual(auto_invest_4hr.main(
                    ["--date", "2026-12-18", "--session", "1315", "--dry-run"]
                ), 0)

    def test_submissions_are_recorded_and_not_repeated_for_same_scan(self):
        with patch.object(auto_invest_4hr, "place_equity_buy_order", side_effect=["1", "2", "3", "4"]) as order:
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 0)
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv), "--qty", "2"]), 1)
            self.assertEqual(order.call_count, 2)
            next_scan = self.root / "screener_4hr_2026-12-18_1530.csv"
            write_csv(next_scan, [("ABC", "BUY"), ("DEF", "BUY")])
            self.client.orders.return_value = [
                {"order_id": order_id, "exchange": "NSE", "tradingsymbol": symbol,
                 "transaction_type": "BUY", "status": "REJECTED", "filled_quantity": 0}
                for order_id, symbol in [("1", "ABC"), ("2", "DEF")]
            ]
            self.assertEqual(auto_invest_4hr.main(["--csv", str(next_scan)]), 1)
            self.assertEqual(order.call_count, 2)
            self.assertEqual(auto_invest_4hr.main(
                ["--csv", str(next_scan), "--allow-reentry", "ABC", "--allow-reentry", "DEF"]
            ), 0)
            self.assertEqual(order.call_count, 4)
        with closing(sqlite3.connect(self.database)) as connection:
            rows = connection.execute(
                "SELECT symbol, state, order_id FROM auto_invest_orders ORDER BY order_id"
            ).fetchall()
        self.assertEqual(rows, [("ABC", "accepted", "1"), ("DEF", "accepted", "2"),
                                ("ABC", "accepted", "3"), ("DEF", "accepted", "4")])

    def test_bse_holding_does_not_block_buy_but_nse_holding_is_skipped(self):
        self.client.holdings.return_value = [
            {"exchange": "BSE", "tradingsymbol": "DIFFERENT", "quantity": 1, "t1_quantity": 0},
            {"exchange": "NSE", "tradingsymbol": "ABC", "quantity": 1, "t1_quantity": 0},
        ]
        warnings = io.StringIO()
        with redirect_stderr(warnings), \
             patch.object(auto_invest_4hr, "place_equity_buy_order", return_value="1") as order:
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 0)
        order.assert_called_once_with(symbol="DEF", qty=1, kite_client=self.client)
        self.assertIn("BSE holdings, positions, and orders are not checked", warnings.getvalue())

    def test_failed_or_interrupted_attempt_is_not_retried(self):
        write_csv(self.csv, [("ABC", "BUY")])
        with patch.object(auto_invest_4hr, "place_equity_buy_order", side_effect=TimeoutError("timeout")) as order:
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 1)
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 1)
            self.assertEqual(order.call_count, 1)
        with closing(sqlite3.connect(self.database)) as connection, connection:
            self.assertEqual(connection.execute("SELECT state FROM auto_invest_orders").fetchone()[0], "unknown")
            connection.execute("UPDATE auto_invest_orders SET state='pending'")
        with patch.object(auto_invest_4hr, "place_equity_buy_order") as order:
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 1)
            order.assert_not_called()

    def test_preflight_validates_every_row_before_any_order(self):
        for rows in [
            [("ABC", "BUY"), ("DEF", "SELL")],
            [("ABC", "BUY"), ("NSE:ABC", "BUY")],
            [("ABC", "BUY"), ("BSE:XYZ", "BUY")],
            [("ABC", "BUY"), ("", "BUY")],
        ]:
            with self.subTest(rows=rows), patch.object(auto_invest_4hr, "place_equity_buy_order") as order:
                write_csv(self.csv, rows)
                self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 1)
                order.assert_not_called()
        self.assertFalse(self.database.exists())

    def test_empty_and_dry_run_never_authenticate_or_record(self):
        with patch.object(auto_invest_4hr, "get_kite_client") as client:
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv), "--dry-run"]), 0)
            write_csv(self.csv, [])
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 0)
            client.assert_not_called()
        self.assertFalse(self.database.exists())

    def test_copied_standard_filename_uses_same_scan_key(self):
        copy = self.root / "other" / self.csv.name
        self.assertEqual(auto_invest_4hr.scan_key(self.csv), auto_invest_4hr.scan_key(copy))

    def test_reservation_is_unique_across_database_connections(self):
        first = auto_invest_4hr.open_order_db()
        second = auto_invest_4hr.open_order_db()
        with closing(first), closing(second):
            self.assertEqual(auto_invest_4hr.reserve_order(first, "scan", "ABC", 1), "reserved")
            self.assertEqual(auto_invest_4hr.reserve_order(second, "scan", "ABC", 1), "already_attempted")
            self.assertEqual(auto_invest_4hr.reserve_order(
                second, "another", "ABC", 1, allow_reentry=True
            ), "unresolved_attempt")

    def test_bad_quantity_and_closed_window_do_not_reserve_or_submit(self):
        with patch.object(auto_invest_4hr, "place_equity_buy_order") as order:
            with self.assertRaises(SystemExit):
                auto_invest_4hr.main(["--csv", str(self.csv), "--qty", "0"])
            with patch.object(auto_invest_4hr, "get_order_variety", side_effect=ValueError("closed")):
                self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 1)
            order.assert_not_called()
        self.assertFalse(self.database.exists())

    def test_existing_holdings_pending_and_broker_failure_prevent_orders(self):
        self.client.holdings.return_value = [
            {"exchange": "NSE", "tradingsymbol": "ABC", "quantity": 0, "t1_quantity": 1}
        ]
        self.client.orders.return_value = [
            {"order_id": "external", "exchange": "NSE", "tradingsymbol": "DEF",
             "transaction_type": "BUY", "status": "OPEN", "filled_quantity": 0}
        ]
        with patch.object(auto_invest_4hr, "place_equity_buy_order") as order:
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 0)
            order.assert_not_called()
            self.client.holdings.side_effect = TimeoutError("network")
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 1)
            order.assert_not_called()
        with closing(sqlite3.connect(self.database)) as connection:
            decisions = connection.execute(
                "SELECT symbol, decision FROM investment_decisions ORDER BY id"
            ).fetchall()
        self.assertEqual(decisions, [
            ("ABC", "held_or_filled_today"), ("DEF", "buy_pending"), ("ABC", "broker_check_failed")
        ])

    def test_observed_holding_blocks_reentry_until_explicit_approval(self):
        write_csv(self.csv, [("ABC", "BUY")])
        self.client.holdings.return_value = [
            {"exchange": "NSE", "tradingsymbol": "ABC", "quantity": 1, "t1_quantity": 0}
        ]
        with patch.object(auto_invest_4hr, "place_equity_buy_order", return_value="1") as order:
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 0)
            self.client.holdings.return_value = []
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 1)
            order.assert_not_called()
            self.assertEqual(auto_invest_4hr.main(
                ["--csv", str(self.csv), "--allow-reentry", "ABC"]
            ), 0)
            order.assert_called_once()

    def test_unknown_attempt_requires_explicit_reconciliation_before_reentry(self):
        write_csv(self.csv, [("ABC", "BUY")])
        later = self.root / "screener_4hr_2026-12-18_1530.csv"
        write_csv(later, [("ABC", "BUY")])
        with patch.object(auto_invest_4hr, "place_equity_buy_order", side_effect=[TimeoutError(), "2"]) as order:
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 1)
            self.assertEqual(auto_invest_4hr.main(["--csv", str(later), "--allow-reentry", "ABC"]), 1)
            self.assertEqual(order.call_count, 1)
            self.assertEqual(auto_invest_4hr.main(["--resolve-uncertain", "ABC"]), 0)
            self.assertEqual(auto_invest_4hr.main(["--csv", str(later), "--allow-reentry", "ABC"]), 0)
            self.assertEqual(order.call_count, 2)

    def test_accepted_order_not_in_order_book_cannot_be_overridden_by_approval(self):
        write_csv(self.csv, [("ABC", "BUY")])
        later = self.root / "screener_4hr_2026-12-18_1530.csv"
        write_csv(later, [("ABC", "BUY")])
        with patch.object(auto_invest_4hr, "place_equity_buy_order", return_value="1") as order:
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 0)
            self.assertEqual(auto_invest_4hr.main(["--csv", str(later), "--allow-reentry", "ABC"]), 1)
            order.assert_called_once()
            self.client.orders.return_value = [{
                "order_id": "1", "exchange": "NSE", "tradingsymbol": "ABC",
                "transaction_type": "BUY", "status": "OPEN", "filled_quantity": 0,
            }]
            self.assertEqual(auto_invest_4hr.main(["--resolve-uncertain", "ABC"]), 1)
            order.assert_called_once()

    def test_report_and_status_refresh(self):
        write_csv(self.csv, [("ABC", "BUY")])
        with patch.object(auto_invest_4hr, "place_equity_buy_order", return_value="123"):
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 0)
        self.client.orders.return_value = [{
            "order_id": "123", "exchange": "NSE", "tradingsymbol": "ABC",
            "transaction_type": "BUY", "status": "COMPLETE", "filled_quantity": 1,
        }]
        report = self.root / "history.xlsx"
        self.assertEqual(auto_invest_4hr.main(["--refresh-status", "--report", str(report)]), 0)
        workbook = load_workbook(report, read_only=True)
        try:
            self.assertEqual(workbook.sheetnames, ["Scans", "Decisions", "Exposure", "Orders"])
            rows = list(workbook["Orders"].values)
            self.assertEqual(rows[1][7:9], ("COMPLETE", 1))
        finally:
            workbook.close()
        self.assertEqual(auto_invest_4hr.main(["--report", str(report)]), 1)

    def test_scanner_investor_and_report_share_history(self):
        with patch.object(screener_4hr, "datetime", wraps=datetime) as clock, \
             patch.object(screener_4hr, "latest_4h_status", side_effect=[
                 ("BUY", pd.Timestamp("2026-12-18 09:15", tz=IST), "forming"),
                 ("HOLD", pd.Timestamp("2026-12-17 13:15", tz=IST), "completed"),
             ]), \
             patch.object(auto_invest_4hr, "place_equity_buy_order", return_value="123") as order:
            clock.now.return_value = datetime(2026, 12, 18, 12, 20, tzinfo=IST)
            self.assertEqual(screener_4hr.main(["ABC", "DEF", "--csv", str(self.csv)]), 0)
            self.assertEqual(auto_invest_4hr.main(["--csv", str(self.csv)]), 0)
            order.assert_called_once()
        report = self.root / "combined.xlsx"
        self.assertEqual(auto_invest_4hr.main(["--report", str(report)]), 0)
        workbook = load_workbook(report, read_only=True)
        try:
            scans = list(workbook["Scans"].values)
            self.assertEqual([(row[3], row[4]) for row in scans[1:]], [("ABC", "BUY"), ("DEF", "HOLD")])
            self.assertEqual(list(workbook["Orders"].values)[1][5], "123")
        finally:
            workbook.close()


class PortfolioTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.holdings.return_value = []
        self.client.positions.return_value = {"net": []}
        self.client.orders.return_value = []

    def test_positive_delivery_position_and_partial_buy_are_blocked(self):
        self.client.positions.return_value = {"net": [
            {"exchange": "NSE", "tradingsymbol": "ABC", "product": "CNC", "quantity": 2}
        ]}
        self.client.orders.return_value = [
            {"exchange": "NSE", "tradingsymbol": "DEF", "transaction_type": "BUY",
             "status": "OPEN", "filled_quantity": 1}
        ]
        result = investment_portfolio.read_snapshot(self.client)
        self.assertEqual(result.held, {"ABC", "DEF"})
        self.assertEqual(result.pending, {"DEF"})

    def test_bse_exposure_is_ignored_while_nse_exposure_is_retained(self):
        self.client.holdings.return_value = [
            {"exchange": "BSE", "tradingsymbol": "DIFFERENT", "quantity": 1, "t1_quantity": 0},
            {"exchange": "NSE", "tradingsymbol": "ABC", "quantity": 1, "t1_quantity": 0},
        ]
        self.client.positions.return_value = {"net": [
            {"exchange": "BSE", "tradingsymbol": "DIFFERENT", "product": "CNC", "quantity": 1},
            {"exchange": "NSE", "tradingsymbol": "DEF", "product": "CNC", "quantity": 1},
        ]}
        self.client.orders.return_value = [
            {"exchange": "BSE", "tradingsymbol": "DIFFERENT", "transaction_type": "BUY",
             "status": "OPEN", "filled_quantity": 1},
            {"exchange": "NSE", "tradingsymbol": "GHI", "transaction_type": "BUY",
             "status": "OPEN", "filled_quantity": 0},
        ]
        result = investment_portfolio.read_snapshot(self.client)
        self.assertEqual(result.held, {"ABC", "DEF"})
        self.assertEqual(result.pending, {"GHI"})
        self.assertEqual(result.observed, {"ABC", "DEF"})
        self.assertEqual(result.orders, self.client.orders.return_value)

    def test_malformed_nse_broker_responses_fail_closed(self):
        self.client.holdings.return_value = [{"exchange": "NSE", "tradingsymbol": "ABC", "quantity": 1}]
        with self.assertRaisesRegex(ValueError, "t1_quantity"):
            investment_portfolio.read_snapshot(self.client)
        self.client.holdings.return_value = []
        self.client.orders.return_value = [
            {"exchange": "NSE", "tradingsymbol": "ABC", "transaction_type": "BUY",
             "status": "COMPLETE", "filled_quantity": 0}
        ]
        with self.assertRaisesRegex(ValueError, "completed buy"):
            investment_portfolio.read_snapshot(self.client)


class ZerodhaBuyTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock(
            VARIETY_REGULAR="regular", VARIETY_AMO="amo", EXCHANGE_NSE="NSE",
            TRANSACTION_TYPE_BUY="BUY", PRODUCT_CNC="CNC", ORDER_TYPE_MARKET="MARKET",
            ORDER_TYPE_LIMIT="LIMIT", VALIDITY_DAY="DAY",
        )
        self.client.place_order.return_value = "123"

    def test_token_setup_matches_sell_session_helpers(self):
        with patch.object(zerodha_buy, "load_secrets", return_value=("key", "secret")), \
             patch.object(zerodha_buy, "get_todays_access_token", return_value="token"), \
             patch.object(zerodha_buy, "get_static_ip_proxies",
                          return_value={"https": "http://proxy.test:8080"}), \
             patch.object(zerodha_buy, "KiteConnect") as kite:
            client = zerodha_buy.get_kite_client()
            kite.assert_called_once_with(api_key="key", proxies={"https": "http://proxy.test:8080"})
            client.set_access_token.assert_called_once_with("token")
            self.assertFalse(client.reqsession.trust_env)
        with patch.object(zerodha_buy, "load_secrets", return_value=("key", "secret")), \
             patch.object(zerodha_buy, "get_todays_access_token", return_value=None), \
             patch.object(zerodha_buy, "KiteConnect") as kite:
            with self.assertRaisesRegex(RuntimeError, "No valid Zerodha access token"):
                zerodha_buy.get_kite_client()
            kite.assert_not_called()

    def test_market_and_limit_payloads(self):
        with patch.object(zerodha_buy, "get_order_variety", return_value="regular"):
            self.assertEqual(zerodha_buy.place_equity_buy_order(
                "NSE:abc.NS", 2, kite_client=self.client
            ), "123")
            payload = self.client.place_order.call_args.kwargs
            self.assertEqual(payload["tradingsymbol"], "ABC")
            self.assertEqual(payload["market_protection"], -1)
            self.assertEqual(payload["product"], "CNC")
            zerodha_buy.place_equity_buy_order("ABC", 1, price=100, order_type="LIMIT", kite_client=self.client)
            self.assertNotIn("market_protection", self.client.place_order.call_args.kwargs)

    def test_invalid_limit_order_does_not_reach_broker(self):
        for price in (None, 0, float("nan")):
            with self.subTest(price=price), self.assertRaises(ValueError):
                zerodha_buy.place_equity_buy_order("ABC", 1, price=price, order_type="LIMIT", kite_client=self.client)
        self.client.place_order.assert_not_called()

    def test_order_windows(self):
        for hour, minute, expected in [(13, 20, "regular"), (15, 30, None),
                                       (15, 35, None), (16, 0, "amo"),
                                       (1, 0, None), (5, 30, "amo"), (8, 58, None)]:
            with self.subTest(hour=hour, minute=minute), patch.object(zerodha_buy, "datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime(2026, 12, 18, hour, minute, tzinfo=IST)
                if expected is None:
                    with self.assertRaises(ValueError):
                        zerodha_buy.get_order_variety(self.client)
                else:
                    self.assertEqual(zerodha_buy.get_order_variety(self.client), expected)


if __name__ == "__main__":
    unittest.main()
