import unittest
from unittest.mock import Mock, patch

import pandas as pd
from kiteconnect.exceptions import TokenException
from requests.exceptions import ConnectionError

import sector_status


class ZerodhaPortfolioBalanceTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.holdings.return_value = [{
            "tradingsymbol": "TEST",
            "exchange": "NSE",
            "quantity": 1,
            "t1_quantity": 0,
            "average_price": 100,
            "pnl": 5,
        }]
        patches = [
            patch.object(sector_status, "get_todays_access_token", return_value="token"),
            patch.object(sector_status, "get_kite_client", return_value=self.client),
            patch.object(sector_status, "load_latest_stock_classifications", return_value={}),
            patch.object(sector_status, "load_stock_details_lookup", return_value={}),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def test_equity_balance_and_holdings_are_displayed(self):
        for amount, expected in [(12345.6, "₹12,345.60"), (0, "₹0.00"), (-50, "₹-50.00")]:
            with self.subTest(amount=amount):
                self.client.margins.return_value = {"available": {"live_balance": amount}}
                response = sector_status.zerodha_portfolio()
                page = response.body.decode("utf-8")
                self.assertEqual(response.status_code, 200)
                self.assertIn(expected, page)
                self.assertIn("equity available balance", page)
                self.assertIn("active holdings", page)
                self.assertIn("TEST", page)
                self.assertIn("Daily indicator", page)
                self.assertIn("<th scope=\"col\">Speed score</th>", page)
                self.assertIn("class='speed-score'", page)
                self.assertIn("data-symbol='TEST' data-exchange='NSE'", page)
                self.client.margins.assert_called_with("equity")

    def test_missing_or_invalid_balance_is_visible_without_hiding_holdings(self):
        for payload in [{}, {"available": {}}, {"available": {"live_balance": float("nan")}},
                        {"available": {"live_balance": True}}]:
            with self.subTest(payload=payload):
                self.client.margins.return_value = payload
                page = sector_status.zerodha_portfolio().body.decode("utf-8")
                self.assertIn("Unavailable", page)
                self.assertIn("did not return a valid equity available balance", page)
                self.assertIn("TEST", page)

    def test_balance_request_failure_is_visible_and_holdings_remain_visible(self):
        self.client.margins.side_effect = ConnectionError("<connection failed>")
        response = sector_status.zerodha_portfolio()
        page = response.body.decode("utf-8")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Could not connect to Kite", page)
        self.assertNotIn("&lt;connection failed&gt;", page)
        self.assertIn("Unavailable", page)
        self.assertIn("TEST", page)

    def test_expired_token_redirects_to_login(self):
        self.client.margins.side_effect = TokenException("expired")
        response = sector_status.zerodha_portfolio()
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/login")

    def test_daily_indicator_uses_exchange_and_latest_bar(self):
        data = pd.DataFrame(
            {"stock_status": ["BUY", "DOWNTREND"]},
            index=pd.to_datetime(["2026-12-17", "2026-12-18"]),
        )
        with patch("long_indicator.run_for_symbol", return_value=data) as indicator:
            result = sector_status.portfolio_indicator("test", "bse")
        indicator.assert_called_once_with("BSE:TEST", timeframe="1d")
        self.assertEqual(result["status"], "DOWNTREND")
        self.assertEqual(result["as_of"], "2026-12-18")

    def test_nse_be_series_uses_base_symbol_only_for_indicator(self):
        data = pd.DataFrame(
            {"stock_status": ["BUY"]}, index=pd.to_datetime(["2026-12-18"])
        )
        with patch("long_indicator.run_for_symbol", return_value=data) as indicator:
            result = sector_status.portfolio_indicator("sigmaadv-be", "nse")
        indicator.assert_called_once_with("NSE:SIGMAADV", timeframe="1d")
        self.assertEqual(result["symbol"], "SIGMAADV-BE")
        self.assertEqual(result["lookup_symbol"], "SIGMAADV")
        self.assertEqual(result["status"], "BUY")

    def test_be_suffix_is_not_removed_from_bse_or_symbol_middle(self):
        data = pd.DataFrame(
            {"stock_status": ["BUY"]}, index=pd.to_datetime(["2026-12-18"])
        )
        for symbol, exchange in [("ABC-BE", "BSE"), ("ABC-BE-X", "NSE")]:
            with self.subTest(symbol=symbol, exchange=exchange):
                with patch("long_indicator.run_for_symbol", return_value=data) as indicator:
                    result = sector_status.portfolio_indicator(symbol, exchange)
                indicator.assert_called_once_with(f"{exchange}:{symbol}", timeframe="1d")
                self.assertEqual(result["lookup_symbol"], symbol)

    def test_indicator_errors_are_not_reported_as_signals(self):
        with patch("long_indicator.run_for_symbol") as indicator:
            for symbol, exchange in [("TEST", "UNKNOWN"), ("../TEST", "NSE")]:
                with self.subTest(symbol=symbol, exchange=exchange):
                    with self.assertRaises(sector_status.HTTPException) as error:
                        sector_status.portfolio_indicator(symbol, exchange)
                    self.assertEqual(error.exception.status_code, 422)
            indicator.assert_not_called()
            indicator.return_value = pd.DataFrame(
                {"stock_status": [None]}, index=pd.to_datetime(["2026-12-18"])
            )
            for symbol in ["TEST", "SIGMAADV-BE"]:
                with self.subTest(symbol=symbol):
                    with self.assertLogs(level="ERROR"):
                        with self.assertRaises(sector_status.HTTPException) as error:
                            sector_status.portfolio_indicator(symbol, "NSE")
                    self.assertEqual(error.exception.status_code, 502)

    def test_indicator_requires_current_login(self):
        with patch.object(sector_status, "get_todays_access_token", return_value=None):
            with self.assertRaises(sector_status.HTTPException) as error:
                sector_status.portfolio_indicator("TEST", "NSE")
        self.assertEqual(error.exception.status_code, 401)

    def test_sector_indicator_does_not_require_zerodha_login(self):
        data = pd.DataFrame(
            {"stock_status": ["STRONG_BUY"]}, index=pd.to_datetime(["2026-12-18"])
        )
        with patch.object(sector_status, "get_todays_access_token", return_value=None):
            with patch("long_indicator.run_for_symbol", return_value=data) as indicator:
                result = sector_status.daily_indicator("test", "nse")
        indicator.assert_called_once_with("NSE:TEST", timeframe="1d")
        self.assertEqual(result["status"], "STRONG_BUY")
        self.assertEqual(result["as_of"], "2026-12-18")

    def test_sector_indicator_rejects_invalid_and_unavailable_data(self):
        with patch("long_indicator.run_for_symbol", return_value=pd.DataFrame()) as indicator:
            with self.assertRaises(sector_status.HTTPException) as error:
                sector_status.daily_indicator("../TEST", "NSE")
            self.assertEqual(error.exception.status_code, 422)
            indicator.assert_not_called()
            with self.assertLogs(level="ERROR"):
                with self.assertRaises(sector_status.HTTPException) as error:
                    sector_status.daily_indicator("TEST", "NSE")
            self.assertEqual(error.exception.status_code, 502)


class SectorIndicatorPageTests(unittest.TestCase):
    def test_weekly_rows_have_indicator_before_notes_without_old_status_sort(self):
        symbols = ["AAA", "MMM", "ZZZ"]
        week = {
            "symbols": symbols, "market_caps": {}, "label": "Week 1",
            "date_range": "Dec 1–7", "stock_count": 3,
        }
        summary = {"months": [{
            "key": "2026-12", "label": "December 2026",
            "sectors": [{"name": "Healthcare", "symbols": symbols, "weekly_stocks": [week]}],
        }]}
        with patch.object(sector_status, "build_sector_summary", return_value=summary), \
             patch.object(sector_status, "load_stock_details_lookup", return_value={}), \
             patch.object(sector_status, "load_stock_notes", return_value={}), \
             patch.object(sector_status, "load_stock_ignores", return_value={"AAA"}), \
             patch.object(sector_status, "load_stock_investments", return_value={"ZZZ"}):
            page = sector_status.sector_detail("2026-12", "Healthcare").body.decode("utf-8")
        self.assertIn(
            "<th scope='col'>Daily indicator</th><th scope='col'>Speed score</th>"
            "<th scope='col'>Stock note</th>", page
        )
        self.assertIn("data-indicator-sort='sector'", page)
        self.assertIn("data-indicator-endpoint='/api/daily-indicator'", page)
        self.assertIn("Copy buy and strong buy symbols", page)
        self.assertIn('document.querySelectorAll("#week-grid .stock-row")', page)
        self.assertIn('["BUY", "STRONG_BUY"].includes(row.dataset.indicatorStatus)', page)
        self.assertIn('sectorCopyButton.nextElementSibling.textContent = "No buy signals"', page)
        for symbol in symbols:
            self.assertIn(f"data-symbol='{symbol}' data-exchange='NSE'", page)
        self.assertLess(page.index("data-symbol='AAA'>"), page.index("data-symbol='MMM'>"))
        self.assertLess(page.index("data-symbol='MMM'>"), page.index("data-symbol='ZZZ'>"))


class ShortlistIndicatorPageTests(unittest.TestCase):
    def test_shortlist_indicator_precedes_notes_without_changing_order(self):
        classifications = {
            "AAA": {"sector": "Healthcare", "market_cap": "Large Cap"},
            "ZZZ": {"sector": "Healthcare", "market_cap": "Small Cap"},
        }
        details = {
            "AAA": {"industry": "Zeta", "name": "First"},
            "ZZZ": {"industry": "Alpha", "name": "Second"},
        }
        with patch.object(sector_status, "load_stock_investments", return_value={"AAA", "ZZZ"}), \
             patch.object(sector_status, "load_latest_stock_classifications", return_value=classifications), \
             patch.object(sector_status, "load_stock_details_lookup", return_value=details), \
             patch.object(sector_status, "load_stock_notes", return_value={"ZZZ": "Existing note"}):
            page = sector_status.invested_stocks().body.decode("utf-8")
        self.assertIn(
            '<th scope="col">Daily indicator</th><th scope="col">Speed score</th>'
            '<th scope="col">Notes</th>', page
        )
        self.assertIn("class='speed-score'", page)
        self.assertIn(
            "class='investment-table' data-indicator-sort='shortlist' "
            "data-indicator-endpoint='/api/daily-indicator'", page
        )
        self.assertNotIn("data-indicator-sort='sector'", page)
        self.assertIn("data-indicator-sort='shortlist'", page)
        self.assertIn("data-symbol='ZZZ' data-exchange='NSE'", page)
        self.assertIn("Existing note", page)
        self.assertLess(page.index("data-symbol='ZZZ'>"), page.index("data-symbol='AAA'>"))


if __name__ == "__main__":
    unittest.main()
