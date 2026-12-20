import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd
from openpyxl import Workbook
from kiteconnect.exceptions import PermissionException
from starlette.requests import Request

import investment_history
import investment_workflow as workflow
import screener_4hr
import sector_status
import settings_store
from investment_portfolio import PortfolioSnapshot, read_snapshot as read_real_snapshot


class InvestmentWorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.workbook = root / "master.xlsx"
        Workbook().save(self.workbook)
        self.patchers = [
            patch.object(investment_history, "DATABASE_FILE", root / "history.db"),
            patch.object(workflow, "ROOT", root),
            patch.object(sector_status, "MASTERDATA_PATH", self.workbook),
            patch("investment_portfolio.read_snapshot", return_value=PortfolioSnapshot(set(), set(), set(), [])),
            patch("zerodha_buy.get_order_variety", return_value="regular"),
        ]
        for item in self.patchers:
            item.start()
            self.addCleanup(item.stop)
        self.now = datetime.now(investment_history.IST)
        self.candle = pd.Timestamp(self.now.replace(hour=9, minute=15, second=0, microsecond=0))
        candle_patch = patch.object(workflow, "scan_4h_window", return_value=(self.candle, "1315"))
        candle_patch.start()
        self.addCleanup(candle_patch.stop)
        self.key = f"4hr:{self.candle:%Y-%m-%d}:1315"
        self.signal_candle = (self.now - timedelta(days=1)).replace(hour=13, minute=15, second=0, microsecond=0)
        self.client = Mock()
        self.client.profile.return_value = {"user_id": "TESTACCOUNT"}
        self.client.margins.return_value = {"available": {"live_balance": 100000}}
        self.client.quote.side_effect = lambda *symbols: {
            symbol: {"last_price": 100 if symbol == "NSE:ABC" else 200}
            for symbol in symbols
        }
        self.client.instruments.return_value = [
            {"exchange": "NSE", "instrument_type": "EQ", "tradingsymbol": symbol, "tick_size": .05}
            for symbol in ("ABC", "DEF")
        ]
        self.client.GTT_TYPE_SINGLE = "single"
        self.client.EXCHANGE_NSE = "NSE"
        self.client.TRANSACTION_TYPE_SELL = "SELL"
        self.client.ORDER_TYPE_LIMIT = "LIMIT"
        self.client.PRODUCT_CNC = "CNC"
        self.market = Mock(return_value={
            "atr": 10, "atr_period_days": 14, "ema_10": 90, "ema_20": 85, "rsi_14": 60,
        })
        self.settings = SimpleNamespace(atr_multiplier=2, investment_price_source="zerodha")

    def review(self):
        signals = [("ABC", "BUY"), ("DEF", "STRONG_BUY")]
        investment_history.record_scan(
            self.candle.isoformat(), Path("review.csv"),
            [(symbol, signal, None) for symbol, signal in signals],
            {symbol: (self.signal_candle.isoformat(), "completed") for symbol, _ in signals},
        )
        db = workflow.connect()
        try:
            run_id = db.execute("SELECT MAX(id) FROM investment_scan_runs").fetchone()[0]
        finally:
            db.close()
        with patch.object(workflow, "run_scan", return_value=(run_id, self.key, signals)):
            return workflow.create_review(
                self.client, self.market, self.settings, lambda symbols: {}, lambda: {}
            )

    def approve(self, batch, symbols=("ABC",)):
        return workflow.approve_batch(self.client, batch["id"], list(symbols), 2)

    def request(self):
        return Request({
            "type": "http", "method": "POST", "scheme": "http", "path": "/",
            "server": ("127.0.0.1", 8001),
            "headers": [(b"host", b"127.0.0.1:8001"), (b"origin", b"http://127.0.0.1:8001")],
        })

    def test_scan_signals_remain_available_when_quote_permission_is_denied(self):
        investment_history.record_scan(
            self.candle.isoformat(), Path("older.csv"), [("OLD", "HOLD", None)]
        )

        def run(command, **kwargs):
            output = Path(command[-1])
            output.write_text("symbol,status\nABC,BUY\nDEF,STRONG_BUY\n", encoding="utf-8")
            investment_history.record_scan(
                self.candle.isoformat(), output,
                [("ABC", "BUY", None), ("DEF", "STRONG_BUY", None), ("BAD", None, "missing")],
                {"ABC": (self.signal_candle.isoformat(), "completed"),
                 "DEF": (self.signal_candle.isoformat(), "completed")},
            )
            return SimpleNamespace(returncode=0, stderr="")

        with patch.object(workflow.subprocess, "run", side_effect=run) as scan, \
             patch.object(sector_status, "get_kite_client", side_effect=AssertionError("broker accessed")):
            results = sector_status.run_investment_signals(self.request())
        self.assertEqual([(row["symbol"], row["status"]) for row in results["signals"]],
                         [("ABC", "BUY"), ("DEF", "STRONG_BUY")])
        self.assertEqual(results["errors"], [{"symbol": "BAD", "error": "missing"}])
        self.assertEqual(sector_status.latest_investment_signals(), results)
        self.client.quote.side_effect = PermissionException("Insufficient permission for that call.")
        with patch.object(sector_status, "get_kite_client", return_value=self.client), \
             patch.object(sector_status, "load_application_settings", return_value=self.settings), \
             patch.object(sector_status, "fetch_stock_setup_market_data", self.market), \
             patch.object(sector_status, "load_latest_stock_classifications", return_value={}), \
             patch.object(sector_status, "load_stock_details_lookup", return_value={}), \
             patch("zerodha_buy.place_equity_buy_order") as buy, \
             patch.object(workflow.subprocess, "run") as second_scan:
            with self.assertRaises(sector_status.HTTPException) as error:
                sector_status.prepare_investment_review(
                    sector_status.InvestmentPreparation(scan_run_id=results["id"]), self.request()
                )
            self.assertIn("Insufficient permission", error.exception.detail)
            self.assertEqual(sector_status.latest_investment_signals(), results)
            self.client.quote.side_effect = lambda *symbols: {
                symbol: {"last_price": 100 if symbol == "NSE:ABC" else 200} for symbol in symbols
            }
            batch = sector_status.prepare_investment_review(
                sector_status.InvestmentPreparation(scan_run_id=results["id"]), self.request()
            )
            self.assertEqual([item["symbol"] for item in batch["items"]], ["ABC", "DEF"])
            second_scan.assert_not_called()
            buy.assert_not_called()
        scan.assert_called_once()

    def test_saved_scan_revalidation_rejects_expired_or_modified_output(self):
        def run(command, **kwargs):
            output = Path(command[-1])
            output.write_text("symbol,status\nABC,BUY\n", encoding="utf-8")
            investment_history.record_scan(
                self.candle.isoformat(), output, [("ABC", "BUY", None)],
                {"ABC": (self.signal_candle.isoformat(), "completed")},
            )
            return SimpleNamespace(returncode=0, stderr="")

        with patch.object(workflow.subprocess, "run", side_effect=run):
            run_id, _, _ = workflow.run_scan()
        db = workflow.connect()
        with db:
            db.execute("UPDATE investment_scan_runs SET scanned_at=? WHERE id=?",
                       ((self.now - timedelta(hours=2)).isoformat(), run_id))
            output = Path(db.execute(
                "SELECT output_path FROM investment_scan_runs WHERE id=?", (run_id,)
            ).fetchone()[0])
        db.close()
        with self.assertRaisesRegex(ValueError, "expired"):
            workflow.load_review_scan(run_id)
        db = workflow.connect()
        with db:
            db.execute("UPDATE investment_scan_runs SET scanned_at=? WHERE id=?",
                       (investment_history.timestamp(), run_id))
        db.close()
        output.write_text("symbol,status\nDEF,BUY\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "does not match"):
            workflow.load_review_scan(run_id)

    def test_scan_age_blocks_approval_and_unsent_orders(self):
        batch = self.review()
        db = workflow.connect()
        with db:
            db.execute("UPDATE investment_scan_runs SET scanned_at=? WHERE id=?",
                       ((self.now - timedelta(hours=2)).isoformat(), batch["scan_run_id"]))
        db.close()
        with self.assertRaisesRegex(ValueError, "scan has expired"):
            self.approve(batch)
        db = workflow.connect()
        with db:
            db.execute("UPDATE investment_scan_runs SET scanned_at=? WHERE id=?",
                       (investment_history.timestamp(), batch["scan_run_id"]))
        db.close()
        self.approve(batch)
        db = workflow.connect()
        with db:
            db.execute("UPDATE investment_scan_runs SET scanned_at=? WHERE id=?",
                       ((self.now - timedelta(hours=25)).isoformat(), batch["scan_run_id"]))
        db.close()
        with patch("zerodha_buy.place_equity_buy_order") as buy:
            workflow.monitor_once(lambda: self.client, Mock())
        self.assertEqual(workflow.get_batch(batch["id"])["state"], "halted")
        buy.assert_not_called()

    def test_scan_output_must_match_successful_record(self):
        def run(command, **kwargs):
            output = Path(command[-1])
            output.write_text("symbol,status\nABC,BUY\n", encoding="utf-8")
            investment_history.record_scan(
                self.candle.isoformat(), output, [("ABC", "BUY", None), ("DEF", "SELL", None)],
                {"ABC": (self.signal_candle.isoformat(), "completed"),
                 "DEF": (self.signal_candle.isoformat(), "completed")},
            )
            return SimpleNamespace(returncode=0, stderr="")

        with patch.object(workflow.subprocess, "run", side_effect=run):
            _, key, signals = workflow.run_scan()
            self.assertEqual((key, signals), (self.key, [("ABC", "BUY")]))

        def mismatch(command, **kwargs):
            output = Path(command[-1])
            output.write_text("symbol,status\nABC,BUY\n", encoding="utf-8")
            investment_history.record_scan(self.candle.isoformat(), output, [("ABC", "SELL", None)])
            return SimpleNamespace(returncode=0, stderr="")

        with patch.object(workflow.subprocess, "run", side_effect=mismatch):
            with self.assertRaisesRegex(ValueError, "does not match"):
                workflow.run_scan()

    def test_morning_review_scan_accepts_recorded_forming_candle(self):
        morning = self.candle.to_pydatetime().replace(hour=10, minute=0)

        def run(command, **kwargs):
            output = Path(command[-1])
            output.write_text("symbol,status\nABC,BUY\n", encoding="utf-8")
            investment_history.record_scan(
                self.candle.isoformat(), output, [("ABC", "BUY", None)],
                {"ABC": (self.candle.isoformat(), "forming")},
            )
            return SimpleNamespace(returncode=0, stderr="")

        with patch.object(workflow, "datetime", wraps=datetime) as clock, \
             patch.object(workflow.subprocess, "run", side_effect=run):
            clock.now.return_value = morning
            _, key, signals = workflow.run_scan()
        self.assertEqual((key, signals), (self.key, [("ABC", "BUY")]))

    def test_partial_scan_to_review_preserves_successes_and_reports_failures(self):
        morning = self.candle.to_pydatetime().replace(hour=10, minute=0)

        def run(command, **kwargs):
            code = screener_4hr.main(["ABC", "BROKEN/TICKER", "DEF", "--csv", command[-1]])
            return SimpleNamespace(returncode=code, stderr="")

        with patch.object(workflow, "datetime", wraps=datetime) as workflow_clock, \
             patch.object(screener_4hr, "datetime", wraps=datetime) as scan_clock, \
             patch.object(workflow.subprocess, "run", side_effect=run), \
             patch.object(screener_4hr, "latest_4h_status", side_effect=[
                 ("BUY", self.candle, "forming"),
                 ValueError("No matching candle"),
                 ("STRONG_BUY", pd.Timestamp(self.signal_candle), "completed"),
             ]):
            workflow_clock.now.return_value = morning
            scan_clock.now.return_value = morning
            batch = workflow.create_review(
                self.client, self.market, self.settings, lambda symbols: {}, lambda: {}
            )
        a, b = batch["items"]
        self.assertEqual((a["candle_start"], a["candle_state"]), (self.candle.isoformat(), "forming"))
        self.assertEqual((b["candle_start"], b["candle_state"]), (self.signal_candle.isoformat(), "completed"))
        self.assertEqual(
            batch["scan_errors"], [{"symbol": "BROKEN/TICKER", "error": "No matching candle"}]
        )
        self.assertEqual(workflow.get_batch(batch["id"])["scan_errors"], batch["scan_errors"])

    def test_partial_scan_without_buy_signals_still_reports_failures(self):
        morning = self.candle.to_pydatetime().replace(hour=10, minute=0)

        def run(command, **kwargs):
            code = screener_4hr.main(["ABC", "DEF", "--csv", command[-1]])
            return SimpleNamespace(returncode=code, stderr="")

        with patch.object(workflow, "datetime", wraps=datetime) as workflow_clock, \
             patch.object(screener_4hr, "datetime", wraps=datetime) as scan_clock, \
             patch.object(workflow.subprocess, "run", side_effect=run), \
             patch.object(screener_4hr, "latest_4h_status", side_effect=[
                 ("HOLD", self.candle, "forming"), ValueError("missing data"),
             ]):
            workflow_clock.now.return_value = morning
            scan_clock.now.return_value = morning
            batch = workflow.create_review(
                self.client, self.market, self.settings, lambda symbols: {}, lambda: {}
            )
        self.assertEqual(batch["items"], [])
        self.assertEqual(batch["scan_errors"], [{"symbol": "DEF", "error": "missing data"}])
        self.client.quote.assert_not_called()

    def test_sizing_uses_same_starting_cash_and_approval_rechecks_cash(self):
        batch = self.review()
        a, b = batch["items"]
        self.assertEqual((a["quantity"], b["quantity"]), (50, 50))
        self.assertEqual((a["stop"], b["stop"]), (80, 180))
        self.assertEqual((a["candle_start"], a["candle_state"]), (self.signal_candle.isoformat(), "completed"))
        self.client.margins.return_value = {"available": {"live_balance": 6000}}
        with self.assertRaisesRegex(ValueError, "exceeds available cash"):
            self.approve(batch, ("ABC", "DEF"))
        self.assertEqual(workflow.get_batch(batch["id"])["state"], "review")

    def test_old_yahoo_quote_is_used_through_buy_and_gtt(self):
        self.settings.investment_price_source = "yfinance"
        self.client.quote.side_effect = PermissionException("No quote permission")
        def ticker(symbol):
            return Mock(get_history_metadata=Mock(return_value={
                "symbol": symbol, "regularMarketPrice": {"ABC.NS": 100, "DEF.NS": 200}[symbol],
                "regularMarketTime": self.now - timedelta(days=30),
            }))
        with patch.object(workflow.yf, "Ticker", side_effect=ticker) as yahoo, \
             patch("zerodha_buy.place_equity_buy_order", return_value="123") as buy:
            batch = self.review()
            self.assertEqual(batch["price_source"], "yfinance")
            self.settings.investment_price_source = "zerodha"
            self.approve(batch)
            workflow.monitor_once(lambda: self.client, Mock())
            self.client.order_history.return_value = [{
                "status": "COMPLETE", "filled_quantity": 50, "average_price": 100,
                "exchange_timestamp": self.now,
            }]
            workflow.monitor_once(lambda: self.client, Mock())
            self.client.place_gtt.return_value = {"trigger_id": 321}
            workflow.monitor_once(lambda: self.client, Mock())
        self.assertEqual([call.args[0] for call in yahoo.call_args_list],
                         ["ABC.NS", "DEF.NS", "ABC.NS", "ABC.NS", "ABC.NS"])
        self.client.quote.assert_not_called()
        buy.assert_called_once()
        self.assertEqual(self.client.place_gtt.call_args.kwargs["last_price"], 100)

    def test_existing_batches_default_to_zerodha_after_migration(self):
        db = investment_history.connect()
        with db:
            db.execute(
                "CREATE TABLE investment_batches (id TEXT PRIMARY KEY, scan_key TEXT NOT NULL, "
                "scan_run_id INTEGER NOT NULL, created_at TEXT NOT NULL, balance REAL NOT NULL, "
                "state TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', discount REAL NOT NULL DEFAULT 2, "
                "account_id TEXT NOT NULL DEFAULT '')"
            )
            db.execute(
                "INSERT INTO investment_batches (id, scan_key, scan_run_id, created_at, balance, state) "
                "VALUES ('old', 'scan', 1, '2026-01-01', 100, 'review')"
            )
        db.close()
        db = workflow.connect()
        try:
            self.assertEqual(db.execute(
                "SELECT price_source FROM investment_batches WHERE id='old'"
            ).fetchone()["price_source"], "zerodha")
        finally:
            db.close()

    def test_bse_exposure_allows_review_and_nse_holding_remains_blocked(self):
        self.client.holdings.return_value = [
            {"exchange": "BSE", "tradingsymbol": "DIFFERENT", "quantity": 1, "t1_quantity": 0},
            {"exchange": "NSE", "tradingsymbol": "ABC", "quantity": 1, "t1_quantity": 0},
        ]
        self.client.positions.return_value = {"net": []}
        self.client.orders.return_value = []
        with patch("investment_portfolio.read_snapshot", side_effect=read_real_snapshot), \
             patch("zerodha_buy.place_equity_buy_order", return_value="123") as buy:
            batch = self.review()
            self.assertEqual([item["state"] for item in batch["items"]], ["blocked", "review"])
            self.approve(batch, ("DEF",))
            workflow.monitor_once(lambda: self.client, Mock())
        buy.assert_called_once_with("DEF", 50, kite_client=self.client)
        self.assertEqual(workflow.get_batch(batch["id"])["items"][1]["state"], "waiting")

    def test_investment_review_warns_about_unchecked_bse_exposure(self):
        page = sector_status.investment_review_page().body.decode("utf-8")
        self.assertIn("BSE holdings, positions and orders are not checked for duplicate investments", page)
        self.assertIn("BSE holdings, positions and orders are not checked for duplicates; check Kite first", page)

    def test_filled_order_gets_tradebook_and_verified_gtt(self):
        batch = self.review()
        self.approve(batch)
        with patch("zerodha_buy.place_equity_buy_order", return_value="123") as buy:
            workflow.monitor_once(lambda: self.client, sector_status._save_investment_fill)
            self.assertEqual(workflow.get_batch(batch["id"])["items"][0]["state"], "waiting")
            self.client.order_history.return_value = [{
                "status": "COMPLETE", "filled_quantity": 50, "average_price": 100,
                "exchange_timestamp": self.now,
            }]
            workflow.monitor_once(lambda: self.client, sector_status._save_investment_fill)
            self.client.place_gtt.return_value = {"trigger_id": 321}
            workflow.monitor_once(lambda: self.client, sector_status._save_investment_fill)
            self.client.get_gtt.return_value = {
                "status": "active", "type": "single",
                "condition": {"exchange": "NSE", "tradingsymbol": "ABC", "trigger_values": [80.0]},
                "orders": [{"exchange": "NSE", "tradingsymbol": "ABC", "transaction_type": "SELL",
                            "quantity": 50, "product": "CNC",
                            "order_type": "LIMIT", "price": 78.4}],
            }
            for _ in range(3):
                workflow.monitor_once(lambda: self.client, sector_status._save_investment_fill)
            result = workflow.get_batch(batch["id"])
            self.assertEqual(result["state"], "complete")
            self.assertEqual(result["items"][0]["gtt_id"], "321")
            self.assertEqual(buy.call_count, 1)
            self.assertEqual(self.client.place_gtt.call_count, 1)
            trade = sector_status.load_tradebook(self.workbook)
            self.assertEqual(len(trade), 1)
            self.assertEqual((trade[0]["quantity"], trade[0]["actual_buy_price"]), (50, 100))
            self.assertEqual((trade[0]["investment_amount"], trade[0]["target_price"]), (5000, 140))
            self.assertIn("daily RSI14: 60", trade[0]["notes"])
            self.assertEqual(trade[0]["screenshot"], "")

    def test_partial_fill_halts_and_prevents_further_buys(self):
        batch = self.review()
        self.approve(batch, ("ABC", "DEF"))
        with patch("zerodha_buy.place_equity_buy_order", return_value="123") as buy:
            workflow.monitor_once(lambda: self.client, Mock())
            self.client.order_history.return_value = [{"status": "OPEN", "filled_quantity": 2}]
            workflow.monitor_once(lambda: self.client, Mock())
            workflow.monitor_once(lambda: self.client, Mock())
            result = workflow.get_batch(batch["id"])
            self.assertEqual(result["state"], "halted")
            self.assertEqual(result["items"][0]["state"], "partial")
            self.assertEqual(buy.call_count, 1)
            with self.assertRaisesRegex(ValueError, "manual reconciliation"):
                self.review()

    def test_next_buy_waits_for_confirmed_gtt(self):
        batch = self.review()
        self.approve(batch, ("ABC", "DEF"))
        with patch("zerodha_buy.place_equity_buy_order", side_effect=["123", "456"]) as buy:
            workflow.monitor_once(lambda: self.client, Mock())
            self.client.order_history.return_value = [{
                "status": "COMPLETE", "filled_quantity": 50, "average_price": 100,
                "exchange_timestamp": self.now,
            }]
            workflow.monitor_once(lambda: self.client, Mock())
            self.client.place_gtt.return_value = {"trigger_id": 321}
            workflow.monitor_once(lambda: self.client, Mock())
            self.assertEqual(buy.call_count, 1)
            self.client.get_gtt.return_value = {
                "status": "active", "type": "single",
                "condition": {"exchange": "NSE", "tradingsymbol": "ABC", "trigger_values": [80.0]},
                "orders": [{"exchange": "NSE", "tradingsymbol": "ABC", "transaction_type": "SELL",
                            "quantity": 50, "product": "CNC", "order_type": "LIMIT", "price": 78.4}],
            }
            workflow.monitor_once(lambda: self.client, Mock())
            workflow.monitor_once(lambda: self.client, Mock())
            workflow.monitor_once(lambda: self.client, Mock())
            self.assertEqual(buy.call_count, 2)

    def test_uncertain_gtt_is_not_retried(self):
        batch = self.review()
        self.approve(batch)
        with patch("zerodha_buy.place_equity_buy_order", return_value="123"):
            workflow.monitor_once(lambda: self.client, Mock())
            self.client.order_history.return_value = [{
                "status": "COMPLETE", "filled_quantity": 50, "average_price": 100,
                "exchange_timestamp": self.now,
            }]
            workflow.monitor_once(lambda: self.client, Mock())
            self.client.place_gtt.side_effect = TimeoutError("timeout")
            workflow.monitor_once(lambda: self.client, Mock())
            workflow.monitor_once(lambda: self.client, Mock())
            result = workflow.get_batch(batch["id"])
            self.assertEqual(result["state"], "halted")
            self.assertEqual(result["items"][0]["state"], "gtt_unknown")
            self.assertEqual(self.client.place_gtt.call_count, 1)

    def test_interrupted_submission_halts_without_retry(self):
        batch = self.review()
        self.approve(batch)
        db = workflow.connect()
        with db:
            db.execute("UPDATE investment_batch_items SET state='submitting' WHERE batch_id=? AND symbol='ABC'", (batch["id"],))
        db.close()
        with patch("zerodha_buy.place_equity_buy_order") as buy:
            workflow.monitor_once(lambda: self.client, Mock())
        self.assertEqual(workflow.get_batch(batch["id"])["state"], "halted")
        buy.assert_not_called()

    def test_account_change_blocks_approval_and_submission(self):
        batch = self.review()
        self.client.profile.return_value = {"user_id": "OTHERACCOUNT"}
        with self.assertRaisesRegex(ValueError, "differs"):
            self.approve(batch)
        self.client.profile.return_value = {"user_id": "TESTACCOUNT"}
        self.approve(batch)
        self.client.profile.return_value = {"user_id": "OTHERACCOUNT"}
        with patch("zerodha_buy.place_equity_buy_order") as buy:
            workflow.monitor_once(lambda: self.client, Mock())
        self.assertEqual(workflow.get_batch(batch["id"])["state"], "halted")
        buy.assert_not_called()

    def test_expired_queued_orders_are_not_submitted(self):
        batch = self.review()
        self.approve(batch)
        db = workflow.connect()
        with db:
            db.execute(
                "UPDATE investment_batches SET created_at=? WHERE id=?",
                ((self.now - timedelta(hours=25)).isoformat(), batch["id"]),
            )
        db.close()
        with patch("zerodha_buy.place_equity_buy_order") as buy:
            workflow.monitor_once(lambda: self.client, Mock())
        self.assertEqual(workflow.get_batch(batch["id"])["state"], "halted")
        buy.assert_not_called()

    def test_stale_or_missing_signal_metadata_blocks_approval_and_queued_buy(self):
        batch = self.review()
        db = workflow.connect()
        with db:
            db.execute(
                "UPDATE investment_batch_items SET candle_start=? WHERE batch_id=? AND symbol='ABC'",
                ((self.now - timedelta(days=4)).isoformat(), batch["id"]),
            )
        db.close()
        with self.assertRaisesRegex(ValueError, "over 3 calendar days"):
            self.approve(batch)
        db = workflow.connect()
        with db:
            db.execute(
                "UPDATE investment_batch_items SET candle_start=? WHERE batch_id=? AND symbol='ABC'",
                (self.signal_candle.isoformat(), batch["id"]),
            )
        db.close()
        self.approve(batch)
        db = workflow.connect()
        with db:
            db.execute(
                "UPDATE investment_batch_items SET candle_start=NULL WHERE batch_id=? AND symbol='ABC'",
                (batch["id"],),
            )
        db.close()
        with patch("zerodha_buy.place_equity_buy_order") as buy:
            workflow.monitor_once(lambda: self.client, Mock())
        self.assertEqual(workflow.get_batch(batch["id"])["state"], "halted")
        buy.assert_not_called()

    def test_submitted_order_without_candle_metadata_is_still_monitored(self):
        batch = self.review()
        self.approve(batch)
        with patch("zerodha_buy.place_equity_buy_order", return_value="123") as buy:
            workflow.monitor_once(lambda: self.client, Mock())
            db = workflow.connect()
            with db:
                db.execute(
                    "UPDATE investment_batch_items SET candle_start=NULL, candle_state=NULL "
                    "WHERE batch_id=? AND symbol='ABC'", (batch["id"],),
                )
            db.close()
            self.client.order_history.return_value = [{
                "status": "COMPLETE", "filled_quantity": 50, "average_price": 100,
                "exchange_timestamp": self.now,
            }]
            save_fill = Mock()
            workflow.monitor_once(lambda: self.client, save_fill)
        self.assertEqual(workflow.get_batch(batch["id"])["items"][0]["state"], "filled")
        save_fill.assert_called_once()
        buy.assert_called_once()

    def test_inactive_gtt_halts_the_batch(self):
        batch = self.review()
        self.approve(batch, ("ABC", "DEF"))
        db = workflow.connect()
        with db:
            db.execute(
                "UPDATE investment_batch_items SET state='gtt_check',gtt_id='12',fill_quantity=50 "
                "WHERE batch_id=? AND symbol='ABC'", (batch["id"],)
            )
        db.close()
        self.client.get_gtt.return_value = {"status": "triggered"}
        with patch("zerodha_buy.place_equity_buy_order") as buy:
            workflow.monitor_once(lambda: self.client, Mock())
            workflow.monitor_once(lambda: self.client, Mock())
        result = workflow.get_batch(batch["id"])
        self.assertEqual(result["state"], "halted")
        self.assertEqual(result["items"][0]["state"], "protection_failed")
        buy.assert_not_called()

    def test_order_actions_require_same_origin(self):
        def request(origin):
            headers = [(b"host", b"127.0.0.1:8001")]
            if origin:
                headers.append((b"origin", origin.encode()))
            return Request({
                "type": "http", "method": "POST", "scheme": "http",
                "path": "/", "server": ("127.0.0.1", 8001), "headers": headers,
            })

        sector_status._require_same_origin(request("http://127.0.0.1:8001"))
        for origin in (None, "http://example.test"):
            with self.assertRaises(sector_status.HTTPException) as error:
                sector_status._require_same_origin(request(origin))
            self.assertEqual(error.exception.status_code, 403)


class InvestmentMonitorLifespanTests(unittest.IsolatedAsyncioTestCase):
    async def test_monitor_starts_and_stops_when_lifespan_raises(self):
        started = threading.Event()
        with patch.object(workflow, "monitor_once", side_effect=lambda *args: started.set()):
            with self.assertRaisesRegex(RuntimeError, "application error"):
                async with sector_status.app.router.lifespan_context(sector_status.app):
                    self.assertTrue(started.wait(timeout=5))
                    self.assertTrue(sector_status._investment_monitor_thread.is_alive())
                    raise RuntimeError("application error")
            self.assertFalse(sector_status._investment_monitor_thread.is_alive())


class InvestmentPriceSourceTests(unittest.TestCase):
    def test_yahoo_quote_does_not_require_a_recent_timestamp(self):
        metadata = {"symbol": "ABC.NS", "regularMarketPrice": 100}
        with patch.object(workflow.yf, "Ticker") as ticker:
            ticker.return_value.get_history_metadata.return_value = metadata
            self.assertEqual(workflow.yahoo_quote_price("ABC"), 100)
            metadata["regularMarketTime"] = datetime(2000, 1, 1, tzinfo=investment_history.IST)
            self.assertEqual(workflow.yahoo_quote_price("ABC"), 100)
            metadata["regularMarketTime"] = None
            self.assertEqual(workflow.yahoo_quote_price("ABC"), 100)
            metadata["regularMarketPrice"] = float("nan")
            with self.assertRaisesRegex(ValueError, "positive and finite"):
                workflow.yahoo_quote_price("ABC")
            metadata.update(regularMarketPrice=100, symbol="DEF.NS")
            with self.assertRaisesRegex(ValueError, "matching quote"):
                workflow.yahoo_quote_price("ABC")

    def test_settings_support_old_files_and_reject_invalid_source(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "settings.json"
            values = {"atr_period_days": 22, "atr_multiplier": 2, "risk_reward_ratio": 2}
            with patch.object(settings_store, "APPLICATION_SETTINGS_PATH", path):
                path.write_text(json.dumps(values), encoding="utf-8")
                settings = settings_store.load_application_settings()
                self.assertEqual(settings.investment_price_source, "zerodha")
                settings.investment_price_source = "yfinance"
                settings_store.save_application_settings(settings)
                self.assertEqual(settings_store.load_application_settings().investment_price_source, "yfinance")
                values["investment_price_source"] = "invalid"
                path.write_text(json.dumps(values), encoding="utf-8")
                with self.assertRaises(ValueError):
                    settings_store.load_application_settings()

    def test_settings_page_preserves_selected_price_source(self):
        settings = settings_store.ApplicationSettings(
            atr_period_days=22, atr_multiplier=2, risk_reward_ratio=2,
            investment_price_source="yfinance",
        )
        with patch.object(sector_status, "load_application_settings", return_value=settings):
            page = sector_status.application_settings_page().body.decode("utf-8")
        self.assertIn('<option value="yfinance" selected>', page)
        self.assertIn('investment_price_source: values.get("investment_price_source")', page)


if __name__ == "__main__":
    unittest.main()
