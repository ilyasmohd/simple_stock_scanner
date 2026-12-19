import csv
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd

import long_indicator
import screener_4hr
import investment_history


IST = ZoneInfo("Asia/Kolkata")


class CompletedCandleTests(unittest.TestCase):
    def test_default_hourly_requests_use_explicit_720_day_range(self):
        index = pd.date_range("2026-12-18 09:15", periods=1, freq="h", tz=IST)
        raw = pd.DataFrame(
            {"Open": 1.0, "High": 2.0, "Low": 0.5, "Close": 1.5},
            index=index,
        )
        with patch("yfinance.Ticker") as ticker:
            ticker.return_value.history.return_value = raw
            for timeframe in ("1h", "2h", "3h", "4h"):
                with self.subTest(timeframe=timeframe):
                    long_indicator.fetch_ohlcv("TEST", timeframe)
                    kwargs = ticker.return_value.history.call_args.kwargs
                    self.assertEqual(kwargs["end"] - kwargs["start"], pd.Timedelta(days=720))
                    self.assertEqual(kwargs["interval"], "1h")
                    self.assertNotIn("period", kwargs)
            long_indicator.fetch_ohlcv("TEST", "4h", period="60d")
            self.assertEqual(ticker.return_value.history.call_args.kwargs["period"], "60d")
            long_indicator.fetch_ohlcv("TEST", "1d")
            self.assertEqual(ticker.return_value.history.call_args.kwargs["period"], "10y")

    def test_scan_window_covers_morning_and_afternoon(self):
        for hour, minute, expected_start, label in [
            (10, 0, "09:15", "1315"),
            (12, 30, "09:15", "1315"),
            (13, 14, "09:15", "1315"),
            (13, 15, "13:15", "1530"),
            (15, 29, "13:15", "1530"),
            (15, 30, "13:15", "1530"),
        ]:
            with self.subTest(hour=hour, minute=minute):
                start, actual_label = screener_4hr.scan_4h_window(
                    datetime(2026, 12, 18, hour, minute, tzinfo=IST)
                )
                self.assertEqual(start.strftime("%H:%M"), expected_start)
                self.assertEqual(actual_label, label)

    def test_forming_candle_uses_matching_current_hour_without_future_data(self):
        index = pd.date_range("2026-12-18 09:15", periods=7, freq="h", tz=IST)
        raw = pd.DataFrame(
            {"open": 1.0, "high": 20.0, "low": 0.5, "close": range(1, 8)},
            index=index,
        )
        for at, last_close in [("10:00", 1), ("12:30", 4), ("13:00", 4)]:
            with self.subTest(at=at):
                base, benchmark, candle, state = long_indicator.select_4h_signal_data(
                    raw, raw, pd.Timestamp(f"2026-12-18 {at}", tz=IST)
                )
                self.assertEqual((candle, state), (index[0], "forming"))
                self.assertEqual(base.iloc[-1]["close"], last_close)
                self.assertEqual(benchmark.iloc[-1]["close"], last_close)
        _, _, candle, state = long_indicator.select_4h_signal_data(
            raw, raw, pd.Timestamp("2026-12-18 13:15", tz=IST)
        )
        self.assertEqual((candle, state), (index[4], "forming"))

    def test_fallback_requires_complete_shared_candle_within_three_calendar_days(self):
        previous = pd.date_range("2026-12-17 09:15", periods=7, freq="h", tz=IST)
        current = pd.date_range("2026-12-18 09:15", periods=4, freq="h", tz=IST)
        index = previous.append(current)
        raw = pd.DataFrame({"open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5}, index=index)
        benchmark = raw.drop(current[2])
        _, _, candle, state = long_indicator.select_4h_signal_data(
            raw, benchmark, pd.Timestamp("2026-12-18 12:30", tz=IST)
        )
        self.assertEqual((candle, state), (previous[4], "completed"))
        _, _, candle, state = long_indicator.select_4h_signal_data(
            raw.loc[previous], raw.loc[previous], pd.Timestamp("2026-12-20 12:30", tz=IST)
        )
        self.assertEqual((candle, state), (previous[4], "completed"))
        with self.assertRaisesRegex(ValueError, "within 3 calendar days"):
            long_indicator.select_4h_signal_data(
                raw.loc[previous], raw.loc[previous], pd.Timestamp("2026-12-21 12:30", tz=IST)
            )

    def test_fallback_rejects_incomplete_later_completed_candle(self):
        index = pd.date_range("2026-12-18 09:15", periods=7, freq="h", tz=IST)
        raw = pd.DataFrame({"open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5}, index=index)
        _, _, candle, state = long_indicator.select_4h_signal_data(
            raw, raw.drop(index[5]), pd.Timestamp("2026-12-18 16:00", tz=IST)
        )
        self.assertEqual((candle, state), (index[0], "completed"))

    def test_forming_signal_runs_full_indicator_on_selected_stock_and_benchmark(self):
        days = pd.bdate_range(end="2026-12-18", periods=45, tz=IST)
        index = pd.DatetimeIndex([
            day + pd.Timedelta(hours=9 + hour, minutes=15)
            for day in days for hour in range(7)
        ])
        def prices(step):
            close = pd.Series([100 + i * step for i in range(len(index))], index=index)
            return pd.DataFrame({
                "open": close, "high": close + 1, "low": close - 1, "close": close,
            })
        with patch.object(long_indicator, "fetch_ohlcv", side_effect=[prices(.1), prices(.05)]) as fetch:
            result = long_indicator.run_for_symbol(
                "TEST", "4h", as_of_4h=pd.Timestamp("2026-12-18 10:00", tz=IST)
            )
        self.assertEqual(fetch.call_args_list[0].args[:2], ("TEST", "1h"))
        self.assertEqual(fetch.call_args_list[1].args[:2], ("NSE:NIFTY", "1h"))
        self.assertEqual(result.index[-1], pd.Timestamp("2026-12-18 09:15", tz=IST))
        self.assertEqual(result.attrs["signal_candle_state"], "forming")
        self.assertIsInstance(result.iloc[-1]["stock_status"], str)

    def test_hourly_data_must_cover_candle_and_excludes_later_bars(self):
        index = pd.date_range("2026-12-18 09:15", periods=7, freq="h", tz=IST)
        raw = pd.DataFrame(
            {"Open": 1.0, "High": 2.0, "Low": 0.5, "Close": 1.5},
            index=index,
        )
        start = index[0]
        with patch("yfinance.Ticker") as ticker:
            ticker.return_value.history.return_value = raw
            result = long_indicator.fetch_ohlcv("TEST", "4h", completed_4h_start=start)
            self.assertEqual(list(result.index), [start])
            ticker.return_value.history.return_value = raw.drop(index[3])
            with self.assertRaisesRegex(ValueError, "Incomplete hourly data"):
                long_indicator.fetch_ohlcv("TEST", "4h", completed_4h_start=start)

            ticker.return_value.history.return_value = raw
            result = long_indicator.fetch_ohlcv("TEST", "4h", completed_4h_start=index[4])
            self.assertEqual(result.index[-1], index[4])
            ticker.return_value.history.return_value = raw.drop(index[6])
            with self.assertRaisesRegex(ValueError, "Incomplete hourly data"):
                long_indicator.fetch_ohlcv("TEST", "4h", completed_4h_start=index[4])

    def test_missing_benchmark_candle_fails(self):
        index = pd.date_range("2026-12-18 09:15", periods=4, freq="h", tz=IST)
        raw = pd.DataFrame(
            {"Open": 1.0, "High": 2.0, "Low": 0.5, "Close": 1.5},
            index=index,
        )
        with patch("yfinance.Ticker") as ticker:
            ticker.side_effect = lambda symbol: unittest.mock.Mock(
                history=unittest.mock.Mock(return_value=raw if symbol == "TEST.NS" else raw.iloc[:-1])
            )
            with self.assertRaisesRegex(ValueError, "Incomplete hourly data for NSE:NIFTY"):
                long_indicator.run_for_symbol("TEST", "4h", completed_4h_start=index[0])


class ScreenerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "history.db"
        database_patch = patch.object(investment_history, "DATABASE_FILE", self.database)
        database_patch.start()
        self.addCleanup(database_patch.stop)

    def test_existing_scan_history_is_migrated_without_losing_results(self):
        with closing(sqlite3.connect(self.database)) as connection:
            with connection:
                connection.execute(
                    "CREATE TABLE investment_scan_results (run_id INTEGER, symbol TEXT, status TEXT, error TEXT)"
                )
                connection.execute(
                    "INSERT INTO investment_scan_results VALUES (1, 'OLD', 'BUY', NULL)"
                )
        with closing(investment_history.connect()) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT symbol, status, candle_start, candle_state FROM investment_scan_results"
                ).fetchone(),
                ("OLD", "BUY", None, None),
            )

    def test_missing_universe_fails_without_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "results.csv"
            with patch.object(screener_4hr, "datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime(2026, 12, 18, 12, 0, tzinfo=IST)
                with patch.object(screener_4hr, "load_invested_from_xlsx", return_value=set()):
                    self.assertEqual(screener_4hr.main(["--csv", str(path)]), 1)
            self.assertFalse(path.exists())

    def test_default_filename_and_candle_selection(self):
        for hour, minute, start_hour, suffix in [(10, 0, 9, "1315"), (12, 30, 9, "1315"), (13, 20, 13, "1530")]:
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as tmp:
                start = pd.Timestamp(2026, 12, 18, start_hour, 15, tz=IST)
                result = pd.DataFrame({"stock_status": ["BUY"]}, index=[start])
                result.attrs.update(signal_candle_start=start, signal_candle_state="forming")
                with patch.object(screener_4hr, "__file__", str(Path(tmp) / "screener_4hr.py")), \
                     patch.object(screener_4hr, "datetime", wraps=datetime) as clock, \
                     patch.object(screener_4hr, "run_for_symbol", return_value=result) as run:
                    clock.now.return_value = datetime(2026, 12, 18, hour, minute, tzinfo=IST)
                    self.assertEqual(screener_4hr.main(["TEST"]), 0)
                    self.assertEqual(run.call_args.kwargs["as_of_4h"], pd.Timestamp(clock.now.return_value))
                path = Path(tmp) / "auto_invest" / f"screener_4hr_2026-12-18_{suffix}.csv"
                with path.open(newline="") as file:
                    self.assertEqual(list(csv.reader(file)), [["symbol", "status"], ["TEST", "BUY"]])

    def test_all_failed_analysis_does_not_overwrite_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "existing.csv"
            path.write_text("existing", encoding="utf-8")
            with patch.object(screener_4hr, "datetime", wraps=datetime) as clock, \
                 patch.object(screener_4hr, "latest_4h_status", side_effect=[
                     ValueError("missing data"), ValueError("no data"),
                 ]):
                clock.now.return_value = datetime(2026, 12, 18, 13, 20, tzinfo=IST)
                self.assertEqual(screener_4hr.main(["GOOD", "BAD", "--csv", str(path)]), 1)
            self.assertEqual(path.read_text(encoding="utf-8"), "existing")
            with closing(sqlite3.connect(self.database)) as connection:
                self.assertEqual(connection.execute("SELECT state FROM investment_scan_runs").fetchone(), ("failed",))

    def test_missing_status_is_an_error(self):
        start = pd.Timestamp(2026, 12, 18, 9, 15, tz=IST)
        result = pd.DataFrame({"stock_status": [None]}, index=[start])
        with patch.object(screener_4hr, "run_for_symbol", return_value=result):
            with self.assertRaisesRegex(ValueError, "Insufficient data"):
                screener_4hr.latest_status("TEST", "4h", start)

    def test_scan_history_records_all_signals_and_failures(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(screener_4hr, "datetime", wraps=datetime) as clock, \
             patch.object(screener_4hr, "latest_4h_status", side_effect=[
                 ("BUY", pd.Timestamp("2026-12-18 09:15", tz=IST), "completed"),
                 ("HOLD", pd.Timestamp("2026-12-17 13:15", tz=IST), "completed"),
                 ValueError("missing"),
             ]):
            clock.now.return_value = datetime(2026, 12, 18, 13, 20, tzinfo=IST)
            path = Path(tmp) / "out.csv"
            warnings = io.StringIO()
            with redirect_stderr(warnings):
                self.assertEqual(screener_4hr.main(["A", "B", "C", "--csv", str(path)]), 0)
            self.assertIn("C: missing", warnings.getvalue())
            self.assertIn("Partial scan", warnings.getvalue())
            with path.open(newline="") as file:
                self.assertEqual(list(csv.reader(file)), [["symbol", "status"], ["A", "BUY"]])
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(connection.execute("SELECT state FROM investment_scan_runs").fetchone(), ("partial",))
            self.assertEqual(
                connection.execute("SELECT symbol, status, error FROM investment_scan_results ORDER BY rowid").fetchall(),
                [("A", "BUY", None), ("B", "HOLD", None), ("C", None, "missing")],
            )
            self.assertEqual(
                connection.execute(
                    "SELECT candle_start, candle_state FROM investment_scan_results ORDER BY rowid"
                ).fetchall(),
                [("2026-12-18T09:15:00+05:30", "completed"),
                 ("2026-12-17T13:15:00+05:30", "completed"), (None, None)],
            )

    def test_successful_scan_records_non_buy_and_history_failure_blocks_output(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(screener_4hr, "datetime", wraps=datetime) as clock, \
             patch.object(screener_4hr, "latest_4h_status", side_effect=[
                 ("BUY", pd.Timestamp("2026-12-18 09:15", tz=IST), "completed"),
                 ("HOLD", pd.Timestamp("2026-12-18 09:15", tz=IST), "completed"),
                 ("BUY", pd.Timestamp("2026-12-18 09:15", tz=IST), "completed"),
             ]):
            clock.now.return_value = datetime(2026, 12, 18, 13, 20, tzinfo=IST)
            path = Path(tmp) / "out.csv"
            self.assertEqual(screener_4hr.main(["A", "B", "--csv", str(path)]), 0)
            with closing(sqlite3.connect(self.database)) as connection:
                self.assertEqual(
                    connection.execute("SELECT symbol, status FROM investment_scan_results ORDER BY rowid").fetchall(),
                    [("A", "BUY"), ("B", "HOLD")],
                )
            path.unlink()
            with patch.object(investment_history, "record_scan", side_effect=sqlite3.OperationalError("locked")):
                self.assertEqual(screener_4hr.main(["A", "--csv", str(path)]), 1)
            self.assertFalse(path.exists())

    def test_workbook_numeric_invested_flag_and_missing_symbol(self):
        with patch("pandas.read_excel", return_value=pd.DataFrame({"Symbol": ["TEST"], "Invested": [1]})):
            self.assertEqual(screener_4hr._read_invested_symbols(Path("test.xlsx")), {"TEST"})
        with patch("pandas.read_excel", return_value=pd.DataFrame({"Symbol": [float("nan")], "Invested": [True]})):
            with self.assertRaisesRegex(ValueError, "no symbol"):
                screener_4hr._read_invested_symbols(Path("test.xlsx"))


if __name__ == "__main__":
    unittest.main()
