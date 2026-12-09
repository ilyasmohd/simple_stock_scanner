"""Focused tests for monthly sector ranking behavior."""

from __future__ import annotations

import csv
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from fastapi import HTTPException
from openpyxl import Workbook, load_workbook
from portfolio import _holding_row, _sell_result
from zerodha_session import (
    callback as zerodha_callback,
    get_static_ip_proxies,
    router as zerodha_session_router,
)
from zerodha_sell import get_kite_client
from symbol_copy import render_copy_button

from sector_status import (
    TRADEBOOK_BASE_HEADERS,
    TRADEBOOK_CORE_HEADERS,
    TRADEBOOK_EXITS_HEADERS,
    TRADEBOOK_EXITS_SHEET_NAME,
    TRADEBOOK_HEADERS,
    TRADEBOOK_LEGACY_HEADERS,
    TRADEBOOK_SHEET_NAME,
    _ensure_tradebook_sheet,
    _render_month,
    _render_primary_navigation,
    _render_weekly_top_five_chart,
    app,
    build_sector_summary,
    home,
    invested_stocks,
    load_latest_stock_classifications,
    load_industry_lookup,
    load_stock_details_lookup,
    load_stock_ignores,
    load_stock_investments,
    load_stock_notes,
    load_tradebook,
    record_trade_exit,
    save_trade_record,
    save_stock_ignore,
    save_stock_investment,
    save_stock_note,
    sector_detail,
    StockIgnoreUpdate,
    StockInvestUpdate,
    StockNoteUpdate,
    TradeRecordAlreadyClosedError,
    TradeExitCreate,
    TradeRecordCreate,
    TradeRecordValidationError,
    create_tradebook_record,
    tradebook_page,
    update_stock_ignore,
    update_stock_investment,
    update_stock_note,
    weekly_sector_rankings,
    zerodha_portfolio,
)


class PrimaryNavigationTests(unittest.TestCase):
    def test_shared_navigation_lists_pages_and_marks_the_current_page(self) -> None:
        navigation = _render_primary_navigation("tradebook", include_refresh=True)

        self.assertIn('aria-label="Primary navigation"', navigation)
        self.assertIn('href="/">Dashboard</a>', navigation)
        self.assertIn('href="/zerodha-portfolio">Portfolio</a>', navigation)
        self.assertIn('href="/short-listed-stocks">Shortlist</a>', navigation)
        self.assertIn(
            'href="/weekly-sector-rankings">Weekly Rankings</a>', navigation
        )
        self.assertIn(
            'href="/tradebook" aria-current=\'page\'>Tradebook</a>', navigation
        )
        self.assertIn(
            'href="/" title="Reload dashboard data">Refresh data</a>', navigation
        )


class BuildSectorSummaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.csv_path = Path(self.temp_dir.name) / "backtest.csv"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write_csv(self, rows: list[dict[str, str]]) -> None:
        with self.csv_path.open("w", newline="", encoding="utf-8") as csv_file:
            writer = csv.DictWriter(
                csv_file,
                fieldnames=["Date", "Symbol", "Marketcapname", "Sector"],
            )
            writer.writeheader()
            writer.writerows(rows)

    def test_ranks_distinct_stocks_and_includes_empty_months(self) -> None:
        self.write_csv(
            [
                {"Date": "05-09-2026 9:30 pm", "Symbol": "aaa", "Marketcapname": "Largecap", "Sector": "Technology"},
                {"Date": "06-09-2026 9:30 pm", "Symbol": "AAA", "Marketcapname": "Largecap", "Sector": "Technology"},
                {"Date": "07-09-2026 9:30 pm", "Symbol": "BBB", "Marketcapname": "Midcap", "Sector": "Technology"},
                {"Date": "08-09-2026 9:30 pm", "Symbol": "CCC", "Marketcapname": "Smallcap", "Sector": "Healthcare"},
                {"Date": "01-11-2026 9:30 pm", "Symbol": "GGG", "Marketcapname": "Smallcap", "Sector": "Healthcare"},
                {"Date": "03-11-2026 9:30 pm", "Symbol": "DDD", "Marketcapname": "Largecap", "Sector": "Healthcare"},
                {"Date": "04-11-2026 9:30 pm", "Symbol": "EEE", "Marketcapname": "Largecap", "Sector": "Healthcare"},
                {"Date": "05-11-2026 9:30 pm", "Symbol": "FFF", "Marketcapname": "Midcap", "Sector": "Technology"},
                {"Date": "08-11-2026 9:30 pm", "Symbol": "HHH", "Marketcapname": "Smallcap", "Sector": "Healthcare"},
                {"Date": "09-11-2026 9:30 pm", "Symbol": "III", "Marketcapname": "Largecap", "Sector": "Healthcare"},
            ]
        )

        summary = build_sector_summary(self.csv_path)

        self.assertEqual(
            [month["label"] for month in summary["months"]],
            ["September 2026", "October 2026", "November 2026"],
        )
        september, october, november = summary["months"]
        self.assertEqual(september["sectors"][0]["name"], "Technology")
        self.assertEqual(september["sectors"][0]["stock_count"], 2)
        self.assertEqual(september["sectors"][0]["symbols"], ["AAA", "BBB"])
        self.assertEqual(
            september["weekly_rankings"][0]["date_range"], "Sep 1–6"
        )
        self.assertEqual(
            september["weekly_rankings"][1]["sectors"],
            [
                {
                    "rank": 1,
                    "name": "Healthcare",
                    "stock_count": 1,
                    "share": 50.0,
                    "market_caps": {
                        "Large Cap": 0,
                        "Mid Cap": 0,
                        "Small Cap": 1,
                    },
                },
                {
                    "rank": 2,
                    "name": "Technology",
                    "stock_count": 1,
                    "share": 50.0,
                    "market_caps": {
                        "Large Cap": 0,
                        "Mid Cap": 1,
                        "Small Cap": 0,
                    },
                },
            ],
        )
        september_technology = september["sectors"][0]
        self.assertEqual(
            september_technology["weekly_stocks"][0]["date_range"], "Sep 1–6"
        )
        self.assertEqual(
            september_technology["weekly_stocks"][0]["symbols"], ["AAA"]
        )
        self.assertEqual(
            september_technology["weekly_stocks"][1]["date_range"], "Sep 7–13"
        )
        self.assertEqual(
            september_technology["weekly_stocks"][1]["symbols"], ["BBB"]
        )
        self.assertEqual(october["total_stocks"], 0)
        self.assertEqual(october["sectors"], [])
        self.assertEqual(november["sectors"][0]["name"], "Healthcare")
        self.assertEqual(november["sectors"][0]["stock_count"], 5)
        november_week_two = november["weekly_rankings"][1]
        self.assertEqual(november_week_two["label"], "Week 2")
        self.assertEqual(november_week_two["total_stocks"], 4)
        self.assertEqual(
            [
                (sector["name"], sector["stock_count"])
                for sector in november_week_two["sectors"]
            ],
            [("Healthcare", 3), ("Technology", 1)],
        )
        self.assertEqual(
            november_week_two["sectors"][0]["market_caps"],
            {"Large Cap": 2, "Mid Cap": 0, "Small Cap": 1},
        )
        self.assertEqual(
            november_week_two["sectors"][1]["market_caps"],
            {"Large Cap": 0, "Mid Cap": 1, "Small Cap": 0},
        )
        self.assertEqual(
            november["sectors"][0]["weekly_stocks"][1]["market_caps"]["DDD"],
            "Large Cap",
        )

        november_healthcare = november["sectors"][0]["weekly_stocks"]
        self.assertEqual(november_healthcare[0]["date_range"], "Nov 1")
        self.assertEqual(november_healthcare[0]["symbols"], ["GGG"])
        self.assertEqual(november_healthcare[1]["date_range"], "Nov 2–8")
        self.assertEqual(november_healthcare[1]["symbols"], ["DDD", "EEE", "HHH"])
        self.assertNotIn("GGG", november_healthcare[1]["symbols"])
        self.assertNotIn("III", november_healthcare[1]["symbols"])
        self.assertEqual(november_healthcare[2]["date_range"], "Nov 9–15")
        self.assertEqual(november_healthcare[2]["symbols"], ["III"])

        september_card = _render_month(september)
        november_card = _render_month(november)
        self.assertIn("Stocks by week in September 2026", september_card)
        self.assertIn(
            "<a class='ticker-chip' href='https://www.tradingview.com/chart/"
            "?symbol=NSE%3AAAA' target='_blank' rel='noopener noreferrer' "
            "aria-label='Open AAA chart on TradingView'>AAA"
            "<span class='ticker-market-cap'>Large Cap</span></a>",
            september_card,
        )
        self.assertIn("data-copy-symbol='AAA'", september_card)
        self.assertIn(
            "href='https://www.tradingview.com/chart/?symbol=NSE%3ABBB'",
            september_card,
        )
        self.assertNotIn("FFF", september_card)
        self.assertIn(
            "href='/sector/2026-09?sector=Technology' target='_blank'",
            september_card,
        )
        self.assertIn("Open in new tab", september_card)
        self.assertIn("Stocks by week in November 2026", november_card)
        self.assertIn("FFF", november_card)

        with patch("sector_status.build_sector_summary", return_value=summary):
            home_page = home()
            weekly_page = weekly_sector_rankings()
        self.assertIn('href="/weekly-sector-rankings"', home_page.body.decode())
        self.assertIn('href="/short-listed-stocks"', home_page.body.decode())
        self.assertIn('href="/tradebook"', home_page.body.decode())
        self.assertIn('href="/zerodha-portfolio"', home_page.body.decode())
        self.assertNotIn("127.0.0.1:8000", home_page.body.decode())

        weekly_html = weekly_page.body.decode()
        self.assertIn("Weekly Sector Rankings", weekly_html)
        self.assertIn("max-width:1920px", weekly_html)
        self.assertIn("minmax(280px,1fr)", weekly_html)
        self.assertNotIn(
            ".top-five-chart-heading h3,.weekly-all-sectors-heading h3 {",
            weekly_html,
        )
        self.assertIn(
            ".top-five-week-heading h4 { margin:0; color:#38465e; font-size:15px; }",
            weekly_html,
        )
        self.assertIn(
            ".top-five-sector-heading a { overflow:hidden; color:#38465e; "
            "font-size:13px;",
            weekly_html,
        )
        self.assertIn("Relative size", weekly_html)
        self.assertIn("Sector and market-cap mix", weekly_html)
        november_chart_start = weekly_html.index(
            "<section class='top-five-chart'",
            weekly_html.index("weekly-month-2026-11"),
        )
        self.assertLess(
            weekly_html.index("<h4>Week 1</h4>", november_chart_start),
            weekly_html.index("<h4>Week 2</h4>", november_chart_start),
        )
        self.assertIn("Bars compare distinct stocks across the month", weekly_html)
        self.assertIn(
            "<span class='market-cap-badge large-cap'><span>Large</span>"
            "<strong>2</strong></span>",
            weekly_html,
        )
        self.assertIn("Healthcare", weekly_html)
        self.assertLess(
            weekly_html.index("weekly-month-2026-11"),
            weekly_html.index("weekly-month-2026-10"),
        )
        all_rankings_start = weekly_html.index(
            "<section class='all-weekly-rankings'"
        )
        for month_key in ("2026-11", "2026-10", "2026-09"):
            chart_section = weekly_html.index(
                f"<section class='weekly-month' id='weekly-month-{month_key}'>"
            )
            self.assertLess(chart_section, all_rankings_start)
            self.assertLess(
                weekly_html.index("<section class='top-five-chart'", chart_section),
                all_rankings_start,
            )
        self.assertIn("Complete weekly rankings", weekly_html)
        self.assertLess(
            weekly_html.index("<h3>Week 3</h3>"),
            weekly_html.index("<h3>Week 2</h3>"),
        )

        with (
            patch("sector_status.build_sector_summary", return_value=summary),
            patch(
                "sector_status.load_stock_details_lookup",
                return_value={
                    "FFF": {
                        "industry": "pHARmaceuticals",
                        "name": "FFF Pharmaceuticals Ltd",
                    }
                },
            ),
            patch(
                "sector_status.load_stock_notes",
                return_value={
                    "DDD": "Already invested.",
                    "FFF": "Review earnings before entry.",
                    "HHH": "Needs follow-up.",
                },
            ),
            patch(
                "sector_status.load_stock_ignores",
                return_value={"FFF", "EEE"},
            ),
            patch(
                "sector_status.load_stock_investments",
                return_value={"DDD"},
            ),
        ):
            september_page = sector_detail("2026-09", "Technology")
            november_page = sector_detail("2026-11", "Technology")
            november_healthcare_page = sector_detail("2026-11", "Healthcare")
        september_html = september_page.body.decode()
        november_html = november_page.body.decode()
        self.assertIn("Stocks selected in September 2026", september_html)
        self.assertIn("AAA", september_html)
        self.assertIn("BBB", september_html)
        self.assertIn("<td class='company-name' title=''></td>", september_html)
        self.assertNotIn("FFF", september_html)
        self.assertIn("<td class='industry-cell'></td>", september_html)
        self.assertIn("Stocks selected in November 2026", november_html)
        self.assertIn("Week 2", november_html)
        self.assertNotIn("GGG", november_html)
        self.assertIn("FFF", november_html)
        self.assertIn("Pharmaceuticals", november_html)
        self.assertIn("<th scope='col'>Symbol</th>", november_html)
        self.assertIn("<th scope='col'>Company name</th>", november_html)
        self.assertNotIn("<th scope='col'>Sector</th>", november_html)
        self.assertIn("<th scope='col'>Industry</th>", november_html)
        self.assertIn("<th scope='col'>Market cap</th>", november_html)
        self.assertIn("<th scope='col'>Stock note</th>", november_html)
        self.assertIn("<th scope='col'>Ignore</th>", november_html)
        self.assertIn("<th scope='col'>Invest</th>", november_html)
        self.assertIn("<td class='market-cap-cell'>Mid Cap</td>", november_html)
        self.assertIn(
            "<td class='company-name' title='FFF Pharmaceuticals Ltd'>"
            "FFF Pharmaceuticals Ltd</td>",
            november_html,
        )
        self.assertIn(
            "<tr class='stock-row ignored' data-symbol='FFF'>", november_html
        )
        self.assertNotIn(
            "<tr class='stock-row ignored has-note' data-symbol='FFF'>",
            november_html,
        )
        self.assertIn(
            "class='stock-ignore-input' type='checkbox' data-symbol='FFF' checked",
            november_html,
        )
        self.assertIn(
            ">Review earnings before entry.</textarea>", november_html
        )
        self.assertIn(
            "<td class='symbol-code'><span class='copy-symbol-control'>"
            "<a href='https://www.tradingview.com/"
            "chart/?symbol=NSE%3AFFF' target='_blank' rel='noopener noreferrer' "
            "aria-label='Open FFF chart on TradingView'>FFF</a>"
            "<button class='copy-symbol-button' type='button' "
            "data-copy-symbol='FFF' title='Copy FFF' aria-label='Copy FFF'>",
            november_html,
        )
        self.assertNotIn("AAA", november_html)
        healthcare_html = november_healthcare_page.body.decode()
        week_two_html = healthcare_html.split("<strong>Week 2</strong>", 1)[1].split(
            "</section>", 1
        )[0]
        self.assertIn("aria-label='Market-cap counts for Week 2'", week_two_html)
        self.assertIn(
            "title='Large Cap: 2 stocks'><span>Large</span><strong>2</strong>",
            week_two_html,
        )
        self.assertIn(
            "title='Mid Cap: 0 stocks'><span>Mid</span><strong>0</strong>",
            week_two_html,
        )
        self.assertIn(
            "title='Small Cap: 1 stock'><span>Small</span><strong>1</strong>",
            week_two_html,
        )
        self.assertIn(
            "<tr class='stock-row invested' data-symbol='DDD'>", week_two_html
        )
        self.assertNotIn(
            "<tr class='stock-row invested has-note' data-symbol='DDD'>",
            week_two_html,
        )
        self.assertIn(
            "<tr class='stock-row has-note' data-symbol='HHH'>",
            week_two_html,
        )
        self.assertIn(".stock-row.has-note td", healthcare_html)
        self.assertIn(
            'row.classList.toggle("has-note", hasNote && !hasStatus)',
            healthcare_html,
        )
        self.assertIn(
            "class='stock-invest-input' type='checkbox' data-symbol='DDD' checked",
            week_two_html,
        )
        self.assertIn(
            "<tr class='stock-row ignored' data-symbol='EEE'>", week_two_html
        )
        self.assertLess(
            week_two_html.index("data-symbol='DDD'"),
            week_two_html.index("data-symbol='HHH'"),
        )
        self.assertLess(
            week_two_html.index("data-symbol='HHH'"),
            week_two_html.index("data-symbol='EEE'"),
        )
        self.assertLess(
            healthcare_html.index("<strong>Week 3</strong>"),
            healthcare_html.index("<strong>Week 2</strong>"),
        )
        self.assertLess(
            healthcare_html.index("<strong>Week 2</strong>"),
            healthcare_html.index("<strong>Week 1</strong>"),
        )
        self.assertIn("GGG", healthcare_html)
        self.assertIn("DDD", week_two_html)
        self.assertNotIn("GGG", week_two_html)

        with patch("sector_status.build_sector_summary", return_value=summary):
            with self.assertRaises(HTTPException) as error:
                sector_detail("2026-10", "Technology")
        self.assertEqual(error.exception.status_code, 404)


    def test_rejects_invalid_dates_instead_of_silently_dropping_rows(self) -> None:
        self.write_csv(
            [{"Date": "not-a-date", "Symbol": "AAA", "Sector": "Technology"}]
        )

        with self.assertRaisesRegex(ValueError, "1 invalid date"):
            build_sector_summary(self.csv_path)

    def test_rejects_missing_required_columns(self) -> None:
        with self.csv_path.open("w", newline="", encoding="utf-8") as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=["Date", "Symbol"])
            writer.writeheader()
            writer.writerow({"Date": "05-09-2026 9:30 pm", "Symbol": "AAA"})

        with self.assertRaisesRegex(ValueError, "Sector"):
            build_sector_summary(self.csv_path)

    def test_invested_stock_details_use_latest_classified_sector_and_market_cap(
        self,
    ) -> None:
        self.write_csv(
            [
                {
                    "Date": "05-11-2026 9:30 pm",
                    "Symbol": "AAA",
                    "Marketcapname": "Largecap",
                    "Sector": "Technology",
                },
                {
                    "Date": "05-09-2026 9:30 pm",
                    "Symbol": "AAA",
                    "Marketcapname": "Midcap",
                    "Sector": "Healthcare",
                },
                {
                    "Date": "06-11-2026 9:30 pm",
                    "Symbol": "BBB",
                    "Marketcapname": "Largecap",
                    "Sector": "Indices",
                },
            ]
        )

        details = load_latest_stock_classifications(
            {"AAA", "BBB", "MISSING"}, self.csv_path
        )

        self.assertEqual(
            details,
            {"AAA": {"sector": "Technology", "market_cap": "Large Cap"}},
        )

    def test_counts_unclassified_symbols_without_including_them_in_sector_ranks(self) -> None:
        self.write_csv(
            [
                {"Date": "05-09-2026 9:30 pm", "Symbol": "AAA", "Sector": "Technology"},
                {"Date": "05-10-2026 9:30 pm", "Symbol": "BBB", "Sector": ""},
                {"Date": "05-11-2026 9:30 pm", "Symbol": "CCC", "Sector": "Healthcare"},
            ]
        )

        summary = build_sector_summary(self.csv_path)

        october = summary["months"][1]
        self.assertEqual(october["total_stocks"], 1)
        self.assertEqual(october["unclassified_stocks"], 1)
        self.assertEqual(october["sectors"], [])

    def test_excludes_indices_from_all_monthly_stock_data(self) -> None:
        self.write_csv(
            [
                {"Date": "05-09-2026 9:30 pm", "Symbol": "NIFTY50", "Sector": "Indices"},
                {"Date": "05-09-2026 9:30 pm", "Symbol": "AAA", "Sector": "Technology"},
                {"Date": "05-10-2026 9:30 pm", "Symbol": "BANKNIFTY", "Sector": "indices"},
                {"Date": "05-10-2026 9:30 pm", "Symbol": "BBB", "Sector": "Financials"},
                {"Date": "05-11-2026 9:30 pm", "Symbol": "SENSEX", "Sector": "Indices"},
                {"Date": "05-11-2026 9:30 pm", "Symbol": "CCC", "Sector": "Healthcare"},
            ]
        )

        summary = build_sector_summary(self.csv_path)

        self.assertEqual(summary["monthly_stock_count"], 3)
        for month in summary["months"]:
            self.assertEqual(month["total_stocks"], 1)
            self.assertNotIn("Indices", [sector["name"] for sector in month["sectors"]])
            self.assertNotIn(
                "NIFTY50",
                [symbol for sector in month["sectors"] for symbol in sector["symbols"]],
            )
        with patch("sector_status.build_sector_summary", return_value=summary):
            page = home()
            weekly_page = weekly_sector_rankings()
        self.assertNotIn("Indices", page.body.decode())
        self.assertNotIn("NIFTY50", page.body.decode())
        self.assertNotIn("Indices", weekly_page.body.decode())
        self.assertNotIn("NIFTY50", weekly_page.body.decode())


class WeeklyTopFiveChartTests(unittest.TestCase):
    def test_chart_limits_each_week_to_five_and_shows_rank_movement(self) -> None:
        def sector(name: str, rank: int, stock_count: int) -> dict[str, object]:
            return {
                "name": name,
                "rank": rank,
                "stock_count": stock_count,
                "market_caps": {
                    "Large Cap": rank,
                    "Mid Cap": rank + 1,
                    "Small Cap": rank + 2,
                },
            }

        month = {
            "key": "2026-11",
            "label": "November 2026",
            "weekly_rankings": [
                {
                    "label": "Week 1",
                    "date_range": "Nov 1",
                    "sectors": [
                        sector("Technology", 1, 10),
                        sector("Healthcare", 2, 9),
                        sector("Financials", 3, 8),
                        sector("Industrials", 4, 7),
                        sector("Consumer", 5, 6),
                        sector("Utilities", 6, 5),
                    ],
                },
                {
                    "label": "Week 2",
                    "date_range": "Nov 2–8",
                    "sectors": [
                        sector("Healthcare", 1, 10),
                        sector("Technology", 2, 9),
                        sector("Financials", 3, 8),
                        sector("Industrials", 4, 7),
                        sector("Consumer", 5, 6),
                        sector("Utilities", 6, 5),
                    ],
                },
            ],
        }

        chart = _render_weekly_top_five_chart(month)

        self.assertEqual(chart.count("class='top-five-entry'"), 10)
        self.assertEqual(chart.count("class='market-cap-badge"), 30)
        self.assertNotIn("Utilities", chart)
        self.assertIn(
            "<div class='top-five-market-caps' "
            "aria-label='Market-cap counts for Technology'>"
            "<span class='market-cap-badge large-cap'><span>Large</span>"
            "<strong>1</strong></span>"
            "<span class='market-cap-badge mid-cap'><span>Mid</span>"
            "<strong>2</strong></span>"
            "<span class='market-cap-badge small-cap'><span>Small</span>"
            "<strong>3</strong></span></div>",
            chart,
        )
        self.assertLess(chart.index("<h4>Week 1</h4>"), chart.index("<h4>Week 2</h4>"))
        self.assertIn(
            "aria-label='Moved down 1 rank(s) since the previous populated week' "
            "title='Moved down 1 rank(s) since the previous populated week'>↓1",
            chart,
        )
        self.assertIn(
            "aria-label='Moved up 1 rank(s) since the previous populated week' "
            "title='Moved up 1 rank(s) since the previous populated week'>↑1",
            chart,
        )


class InvestedStocksPageTests(unittest.TestCase):
    def test_stocks_are_grouped_by_sector_then_industry(self) -> None:
        with (
            patch(
                "sector_status.load_stock_investments",
                return_value={"AAA", "BBB", "CCC"},
            ),
            patch(
                "sector_status.load_latest_stock_classifications",
                return_value={
                    "AAA": {"sector": "Healthcare"},
                    "BBB": {"sector": "Healthcare"},
                    "CCC": {"sector": "Energy"},
                },
            ),
            patch(
                "sector_status.load_stock_details_lookup",
                return_value={
                    "AAA": {"industry": "Pharma"},
                    "BBB": {"industry": "Biotech"},
                    "CCC": {"industry": "Oil & Gas"},
                },
            ),
            patch("sector_status.load_stock_notes", return_value={}),
        ):
            page = invested_stocks()

        page_html = page.body.decode()
        self.assertLess(
            page_html.index(
                "<summary class='investment-sector-heading'>Energy</summary>"
            ),
            page_html.index(
                "<summary class='investment-sector-heading'>Healthcare</summary>"
            ),
        )
        self.assertLess(
            page_html.index("data-symbol='CCC'"),
            page_html.index("data-symbol='BBB'"),
        )
        self.assertLess(
            page_html.index("data-symbol='BBB'"),
            page_html.index("data-symbol='AAA'"),
        )
        self.assertIn("data-copy-symbol='CCC,BBB,AAA'", page_html)
        self.assertIn(
            "<tr class='investment-row' data-symbol='CCC'>"
            "<td class='investment-sno'>1</td>",
            page_html,
        )
        self.assertIn(
            "<tr class='investment-row' data-symbol='BBB'>"
            "<td class='investment-sno'>1</td>",
            page_html,
        )
        self.assertIn(
            "<tr class='investment-row' data-symbol='AAA'>"
            "<td class='investment-sno'>2</td>",
            page_html,
        )
        self.assertIn(
            "sectorRows.forEach((sectorRow, index) =>",
            page_html,
        )

    def test_page_shows_metadata_notes_and_investment_controls(self) -> None:
        with (
            patch("sector_status.load_stock_investments", return_value={"AAA", "BBB"}),
            patch(
                "sector_status.load_latest_stock_classifications",
                return_value={
                    "AAA": {
                        "sector": "Healthcare",
                        "market_cap": "Large Cap",
                    }
                },
            ),
            patch(
                "sector_status.load_stock_details_lookup",
                return_value={
                    "AAA": {
                        "industry": "Pharma & <Biotech>",
                        "name": "Alpha & <Beta> Ltd",
                    },
                },
            ),
            patch(
                "sector_status.load_stock_notes",
                return_value={"AAA": "Review <quarterly> & risk"},
            ),
        ):
            page = invested_stocks()

        page_html = page.body.decode()
        self.assertIn("<title>Invested Stocks | Stock Scanner</title>", page_html)
        self.assertIn(".invest-shell { width:100%; max-width:1920px;", page_html)
        self.assertIn("min-width:1200px; border-collapse:collapse;", page_html)
        self.assertIn(".investment-notes { width:25%; min-width:360px; }", page_html)
        self.assertIn(
            "color:#fff; background:#17243a; font-size:14px;",
            page_html,
        )
        self.assertEqual(
            page_html.count("<details class='investment-sector-group' open>"),
            2,
        )
        self.assertIn('<th scope="col">S. No</th>', page_html)
        self.assertEqual(
            page_html.count("<td class='investment-sno'>1</td>"),
            2,
        )
        self.assertIn('<th scope="col">Company name</th>', page_html)
        self.assertIn("href='https://www.tradingview.com/chart/?symbol=NSE%3AAAA'", page_html)
        self.assertIn("data-copy-symbol='AAA'", page_html)
        self.assertIn(
            "<td class='investment-company-name'>Alpha &amp; &lt;Beta&gt; Ltd</td>",
            page_html,
        )
        self.assertIn('<th scope="col">Industry</th>', page_html)
        self.assertIn(
            "<td class='investment-industry'>Pharma &amp; &lt;Biotech&gt;</td>",
            page_html,
        )
        self.assertIn("<td class='investment-industry'>—</td>", page_html)
        self.assertIn("<td class='investment-company-name'>—</td>", page_html)
        self.assertIn(
            "<summary class='investment-sector-heading'>Healthcare</summary>",
            page_html,
        )
        self.assertIn(
            "<summary class='investment-sector-heading'>—</summary>",
            page_html,
        )
        self.assertNotIn("<th scope='col'>Sector</th>", page_html)
        self.assertIn(
            "<span class='market-cap-pill large-cap'>Large Cap</span>", page_html
        )
        self.assertIn("Review &lt;quarterly&gt; &amp; risk", page_html)
        self.assertIn(
            "class='investment-toggle' type='checkbox' data-symbol='AAA' checked",
            page_html,
        )
        self.assertIn("<span class='market-cap-pill '>—</span>", page_html)
        self.assertIn('fetch("/api/stock-notes"', page_html)
        self.assertIn('fetch("/api/stock-investments"', page_html)

    def test_empty_page_prompts_to_invest_from_a_sector_page(self) -> None:
        with (
            patch("sector_status.load_stock_investments", return_value=set()),
            patch("sector_status.load_stock_notes", return_value={}),
        ):
            page = invested_stocks()

        page_html = page.body.decode()
        self.assertIn("No active investments yet", page_html)
        self.assertIn("Mark a stock as Invest in any sector page", page_html)
        self.assertIn('id="investment-table-wrap" class="investment-table-wrap" hidden', page_html)


class StockNotePersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workbook_path = Path(self.temp_dir.name) / "ticker-master-data.xlsx"
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = "Technology"
        worksheet.append(["Symbol", "Industry"])
        worksheet.append(["AAA", "Software"])
        workbook.save(self.workbook_path)
        workbook.close()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_stock_details_lookup_returns_blank_name_when_column_is_missing(
        self,
    ) -> None:
        self.assertEqual(
            load_stock_details_lookup(self.workbook_path),
            {"AAA": {"industry": "Software", "name": ""}},
        )

    def test_stock_details_lookup_reads_company_names(self) -> None:
        workbook = load_workbook(self.workbook_path)
        worksheet = workbook["Technology"]
        worksheet["C1"] = "Name"
        worksheet["C2"] = "Acme Industries Ltd."
        workbook.save(self.workbook_path)
        workbook.close()

        self.assertEqual(
            load_stock_details_lookup(self.workbook_path),
            {"AAA": {"industry": "Software", "name": "Acme Industries Ltd."}},
        )

    def test_notes_are_added_updated_and_removed_without_changing_stock_sheets(self) -> None:
        self.assertEqual(load_stock_notes(self.workbook_path), {})

        self.assertFalse(
            save_stock_note("newstock", "Watch earnings", self.workbook_path)
        )
        self.assertEqual(
            load_industry_lookup(self.workbook_path),
            {"AAA": "Software"},
        )
        self.assertEqual(
            load_stock_notes(self.workbook_path),
            {"NEWSTOCK": "Watch earnings"},
        )
        self.assertFalse(
            save_stock_note(
                "NEWSTOCK", "Check quarterly risk", self.workbook_path
            )
        )
        self.assertEqual(
            load_stock_notes(self.workbook_path),
            {"NEWSTOCK": "Check quarterly risk"},
        )

        self.assertTrue(save_stock_note("newstock", "  ", self.workbook_path))
        self.assertEqual(load_stock_notes(self.workbook_path), {})

        workbook = load_workbook(self.workbook_path)
        self.assertEqual(workbook["Technology"]["A2"].value, "AAA")
        self.assertEqual(workbook["Technology"]["B2"].value, "Software")
        self.assertEqual(workbook["Stock Notes"].max_row, 1)
        workbook.close()

    def test_ignored_symbols_are_saved_in_a_separate_sheet_and_removed_when_unchecked(
        self,
    ) -> None:
        self.assertEqual(load_stock_ignores(self.workbook_path), set())
        self.assertFalse(save_stock_ignore("newstock", True, self.workbook_path))
        self.assertEqual(load_stock_ignores(self.workbook_path), {"NEWSTOCK"})
        self.assertEqual(load_stock_notes(self.workbook_path), {})
        self.assertEqual(
            load_industry_lookup(self.workbook_path),
            {"AAA": "Software"},
        )

        self.assertTrue(save_stock_ignore("NEWSTOCK", False, self.workbook_path))
        self.assertEqual(load_stock_ignores(self.workbook_path), set())
        workbook = load_workbook(self.workbook_path)
        self.assertEqual(workbook["Ignored Stocks"].max_row, 1)
        workbook.close()

    def test_invest_and_ignore_statuses_are_mutually_exclusive(self) -> None:
        self.assertFalse(
            save_stock_investment("newstock", True, self.workbook_path)
        )
        self.assertEqual(load_stock_investments(self.workbook_path), {"NEWSTOCK"})
        self.assertFalse(save_stock_ignore("NEWSTOCK", True, self.workbook_path))
        self.assertEqual(load_stock_ignores(self.workbook_path), {"NEWSTOCK"})
        self.assertEqual(load_stock_investments(self.workbook_path), set())

        self.assertFalse(
            save_stock_investment("NEWSTOCK", True, self.workbook_path)
        )
        self.assertEqual(load_stock_ignores(self.workbook_path), set())
        self.assertEqual(load_stock_investments(self.workbook_path), {"NEWSTOCK"})

        self.assertTrue(
            save_stock_investment("NEWSTOCK", False, self.workbook_path)
        )
        self.assertEqual(load_stock_investments(self.workbook_path), set())

    def test_note_endpoint_persists_to_the_configured_workbook(self) -> None:
        with patch("sector_status.MASTERDATA_PATH", self.workbook_path):
            saved = update_stock_note(
                StockNoteUpdate(symbol="aaa", note="Watch earnings")
            )
            removed = update_stock_note(StockNoteUpdate(symbol="AAA", note=""))

        self.assertEqual(saved["note"], "Watch earnings")
        self.assertFalse(saved["removed"])
        self.assertTrue(removed["removed"])
        self.assertEqual(load_stock_notes(self.workbook_path), {})

    def test_ignore_endpoint_updates_the_ignore_sheet(self) -> None:
        with patch("sector_status.MASTERDATA_PATH", self.workbook_path):
            ignored = update_stock_ignore(
                StockIgnoreUpdate(symbol="aaa", ignored=True)
            )
            restored = update_stock_ignore(
                StockIgnoreUpdate(symbol="AAA", ignored=False)
            )

        self.assertTrue(ignored["ignored"])
        self.assertFalse(ignored["invested"])
        self.assertFalse(restored["ignored"])
        self.assertFalse(restored["invested"])
        self.assertEqual(load_stock_ignores(self.workbook_path), set())

    def test_investment_endpoint_clears_ignore_status(self) -> None:
        with patch("sector_status.MASTERDATA_PATH", self.workbook_path):
            ignored = update_stock_ignore(
                StockIgnoreUpdate(symbol="aaa", ignored=True)
            )
            invested = update_stock_investment(
                StockInvestUpdate(symbol="AAA", invested=True)
            )
            restored = update_stock_investment(
                StockInvestUpdate(symbol="AAA", invested=False)
            )

        self.assertTrue(ignored["ignored"])
        self.assertTrue(invested["invested"])
        self.assertFalse(invested["ignored"])
        self.assertFalse(restored["invested"])
        self.assertFalse(restored["ignored"])
        self.assertEqual(load_stock_ignores(self.workbook_path), set())
        self.assertEqual(load_stock_investments(self.workbook_path), set())


class TradebookTests(unittest.TestCase):
    SCREENSHOT_BASE64 = (
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADUlEQVR4nGP4z8AAA"
        "AMBAQDJ/pLvAAAAAElFTkSuQmCC"
    )

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.workbook_path = self.root / "ticker-master-data.xlsx"
        self.images_path = self.root / "tradebook_images"
        workbook = Workbook()
        workbook.active.title = "Technology"
        workbook.active.append(["Symbol", "Industry"])
        workbook.active.append(["AAA", "Software"])
        workbook.save(self.workbook_path)
        workbook.close()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def make_trade(self, **overrides: Any) -> TradeRecordCreate:
        values: dict[str, Any] = {
            "symbol": " aaa ",
            "buy_price": 100.5,
            "target_price": 113.5,
            "sector": "Technology",
            "industry": "Software",
            "stop_loss": 94.0,
            "investment_amount": 25000.0,
            "buy_date": "2026-12-03",
            "notes": "Breakout above resistance; strong sector momentum",
            "screenshot_base64": self.SCREENSHOT_BASE64,
        }
        values.update(overrides)
        return TradeRecordCreate(**values)

    def test_saves_trade_and_screenshot_without_changing_sector_sheets(self) -> None:
        with (
            patch("sector_status.MASTERDATA_PATH", self.workbook_path),
            patch("sector_status.TRADEBOOK_IMAGES_PATH", self.images_path),
        ):
            saved = create_tradebook_record(self.make_trade())

        self.assertEqual(saved["symbol"], "AAA")
        self.assertTrue((self.images_path / saved["screenshot"]).is_file())
        saved_trades = load_tradebook(self.workbook_path)
        self.assertEqual(saved_trades[0]["trade_id"], saved["trade_id"])
        self.assertEqual(saved_trades[0]["risk_reward_ratio"], 2)
        self.assertEqual(saved_trades[0]["target_price"], 113.5)
        self.assertEqual(
            saved_trades[0]["notes"],
            "Breakout above resistance; strong sector momentum",
        )

        workbook = load_workbook(self.workbook_path)
        self.assertIn(TRADEBOOK_SHEET_NAME, workbook.sheetnames)
        self.assertEqual(workbook["Technology"]["A2"].value, "AAA")
        self.assertEqual(workbook[TRADEBOOK_SHEET_NAME]["B2"].value, "AAA")
        self.assertEqual(workbook[TRADEBOOK_SHEET_NAME]["L2"].value, 113.5)
        self.assertEqual(
            workbook[TRADEBOOK_SHEET_NAME]["T2"].value,
            "Breakout above resistance; strong sector momentum",
        )
        self.assertEqual(
            workbook[TRADEBOOK_SHEET_NAME]["J2"].hyperlink.target,
            f"../tradebook_images/{saved['screenshot']}",
        )
        workbook.close()

    def test_rejects_non_image_screenshot_before_creating_a_record(self) -> None:
        with self.assertRaises(TradeRecordValidationError):
            save_trade_record(
                self.make_trade(screenshot_base64="bm90IGFuIGltYWdl"),
                self.workbook_path,
                self.images_path,
            )
        self.assertFalse(self.images_path.exists())
        self.assertEqual(load_tradebook(self.workbook_path), [])

    def test_long_setup_requires_stop_buy_target_order(self) -> None:
        with self.assertRaises(TradeRecordValidationError):
            save_trade_record(
                self.make_trade(target_price=98),
                self.workbook_path,
                self.images_path,
            )
        self.assertFalse(self.images_path.exists())

    def test_existing_tradebook_records_get_a_derived_target_price(self) -> None:
        workbook = load_workbook(self.workbook_path)
        worksheet = workbook.create_sheet(TRADEBOOK_SHEET_NAME)
        worksheet.append(TRADEBOOK_BASE_HEADERS)
        worksheet.append(
            [
                "existing-trade",
                "OLD",
                123,
                "Technology",
                "Software",
                110,
                2,
                2000,
                "2026-12-03",
                "existing.png",
                "2026-12-03T10:00:00+03:00",
            ]
        )
        _ensure_tradebook_sheet(workbook)
        workbook.save(self.workbook_path)
        workbook.close()

        trade = load_tradebook(self.workbook_path)[0]
        self.assertEqual(trade["symbol"], "OLD")
        self.assertEqual(trade["risk_reward_ratio"], 2)
        self.assertEqual(trade["target_price"], 149)

    def test_existing_core_tradebook_schema_appends_notes_column(self) -> None:
        workbook = load_workbook(self.workbook_path)
        worksheet = workbook.create_sheet(TRADEBOOK_SHEET_NAME)
        worksheet.append(TRADEBOOK_CORE_HEADERS)
        existing_values = [
            "existing-trade",
            "OLD",
            123,
            "Technology",
            "Software",
            110,
            2,
            2000,
            "2026-12-03",
            "existing.png",
            "2026-12-03T10:00:00+03:00",
            149,
            123,
            10,
            130,
            "2026-12-10",
            30,
            5.69,
            "At or above target",
        ]
        worksheet.append(existing_values)

        _ensure_tradebook_sheet(workbook)
        workbook.save(self.workbook_path)
        workbook.close()

        migrated_workbook = load_workbook(self.workbook_path)
        migrated_sheet = migrated_workbook[TRADEBOOK_SHEET_NAME]
        self.assertEqual(
            [cell.value for cell in migrated_sheet[1]], TRADEBOOK_HEADERS
        )
        self.assertEqual(
            [migrated_sheet.cell(row=2, column=column).value for column in range(1, 20)],
            existing_values,
        )
        self.assertEqual(migrated_sheet["T1"].value, "Notes")
        migrated_workbook.close()
        self.assertEqual(load_tradebook(self.workbook_path)[0]["notes"], "")

    def test_legacy_notes_are_combined_without_losing_other_trade_data(self) -> None:
        workbook = load_workbook(self.workbook_path)
        worksheet = workbook.create_sheet(TRADEBOOK_SHEET_NAME)
        worksheet.append(TRADEBOOK_LEGACY_HEADERS)
        existing_values = [
            "existing-trade",
            "OLD",
            123,
            "Technology",
            "Software",
            110,
            2,
            2000,
            "2026-12-03",
            "existing.png",
            "2026-12-03T10:00:00+03:00",
            149,
            123,
            10,
            130,
            "2026-12-10",
            30,
            5.69,
            "At or above target",
            "Breakout above resistance",
            "Strong sector momentum",
        ]
        worksheet.append(existing_values)

        _ensure_tradebook_sheet(workbook)
        workbook.save(self.workbook_path)
        workbook.close()

        migrated_workbook = load_workbook(self.workbook_path)
        migrated_sheet = migrated_workbook[TRADEBOOK_SHEET_NAME]
        self.assertEqual([cell.value for cell in migrated_sheet[1]], TRADEBOOK_HEADERS)
        self.assertEqual(
            [migrated_sheet.cell(row=2, column=column).value for column in range(1, 20)],
            existing_values[:19],
        )
        self.assertEqual(
            migrated_sheet["T2"].value,
            "Trade thesis:\nBreakout above resistance\n\n"
            "Market conditions:\nStrong sector momentum",
        )
        self.assertEqual(migrated_sheet.max_column, 20)
        migrated_workbook.close()
        self.assertEqual(
            load_tradebook(self.workbook_path)[0]["notes"],
            "Trade thesis:\nBreakout above resistance\n\n"
            "Market conditions:\nStrong sector momentum",
        )

    def test_partial_exits_update_remaining_shares_and_cumulative_results(self) -> None:
        with (
            patch("sector_status.MASTERDATA_PATH", self.workbook_path),
            patch("sector_status.TRADEBOOK_IMAGES_PATH", self.images_path),
        ):
            saved = create_tradebook_record(self.make_trade())
            first_exit = record_trade_exit(
                saved["trade_id"],
                TradeExitCreate(
                    actual_buy_price=101,
                    position_quantity=10,
                    exit_quantity=4,
                    exit_price=110,
                    exit_date="2026-12-10",
                    notes="Take partial profit at resistance",
                ),
            )
            partial_trade = load_tradebook(self.workbook_path)[0]
            self.assertFalse(partial_trade["is_closed"])
            self.assertEqual(partial_trade["exited_quantity"], 4)
            self.assertEqual(partial_trade["remaining_quantity"], 6)
            self.assertEqual(partial_trade["realized_pnl"], 36)
            self.assertEqual(partial_trade["plan_result"], "Partially exited")
            with self.assertRaises(TradeRecordValidationError):
                record_trade_exit(
                    saved["trade_id"],
                    TradeExitCreate(
                        exit_quantity=7,
                        exit_price=115,
                        exit_date="2026-12-11",
                    ),
                    self.workbook_path,
                )
            second_exit = record_trade_exit(
                saved["trade_id"],
                TradeExitCreate(
                    exit_quantity=6,
                    exit_price=115,
                    exit_date="2026-12-11",
                    notes="Target reached; exiting balance",
                ),
                self.workbook_path,
            )
            with self.assertRaises(TradeRecordAlreadyClosedError):
                record_trade_exit(
                    saved["trade_id"],
                    TradeExitCreate(
                        exit_quantity=1,
                        exit_price=110,
                        exit_date="2026-12-12",
                    ),
                    self.workbook_path,
                )

        self.assertEqual(first_exit["realized_pnl"], 36)
        self.assertEqual(first_exit["remaining_quantity"], 6)
        self.assertFalse(first_exit["is_closed"])
        self.assertEqual(second_exit["realized_pnl"], 84)
        self.assertEqual(second_exit["cumulative_realized_pnl"], 120)
        self.assertEqual(second_exit["remaining_quantity"], 0)
        self.assertTrue(second_exit["is_closed"])
        self.assertEqual(second_exit["plan_result"], "At or above target")

        closed_trade = load_tradebook(self.workbook_path)[0]
        self.assertEqual(closed_trade["quantity"], 10)
        self.assertEqual(closed_trade["exited_quantity"], 10)
        self.assertEqual(closed_trade["remaining_quantity"], 0)
        self.assertEqual(closed_trade["exit_price"], 113)
        self.assertEqual(closed_trade["exit_date"], "2026-12-11")
        self.assertEqual(closed_trade["plan_result"], "Mixed vs plan")
        self.assertAlmostEqual(closed_trade["return_percent"], 120 / 1010 * 100)
        self.assertEqual(len(closed_trade["exits"]), 2)
        self.assertEqual(
            closed_trade["exits"][0]["notes"], "Take partial profit at resistance"
        )
        self.assertEqual(
            closed_trade["exits"][1]["notes"], "Target reached; exiting balance"
        )
        workbook = load_workbook(self.workbook_path, read_only=True, data_only=True)
        self.assertEqual(
            [cell.value for cell in workbook[TRADEBOOK_EXITS_SHEET_NAME][1]],
            TRADEBOOK_EXITS_HEADERS,
        )
        workbook.close()

    def test_legacy_closed_trade_is_migrated_into_exit_ledger(self) -> None:
        workbook = load_workbook(self.workbook_path)
        worksheet = workbook.create_sheet(TRADEBOOK_SHEET_NAME)
        worksheet.append(TRADEBOOK_HEADERS)
        worksheet.append(
            [
                "legacy-trade",
                "OLD",
                123,
                "Technology",
                "Software",
                110,
                2,
                2000,
                "2026-12-03",
                "legacy.png",
                "2026-12-03T10:00:00+03:00",
                149,
                123,
                10,
                130,
                "2026-12-10",
                70,
                5.69,
                "Between stop and target",
                "",
            ]
        )
        _ensure_tradebook_sheet(workbook)
        workbook.save(self.workbook_path)
        workbook.close()

        new_trade = save_trade_record(
            self.make_trade(symbol="NEW"),
            self.workbook_path,
            self.images_path,
        )
        record_trade_exit(
            new_trade["trade_id"],
            TradeExitCreate(
                actual_buy_price=100,
                position_quantity=5,
                exit_quantity=2,
                exit_price=93,
                exit_date="2026-12-11",
                notes="Exit below stop",
            ),
            self.workbook_path,
        )

        legacy_trade = next(
            trade for trade in load_tradebook(self.workbook_path)
            if trade["trade_id"] == "legacy-trade"
        )
        self.assertTrue(legacy_trade["is_closed"])
        self.assertEqual(len(legacy_trade["exits"]), 1)
        self.assertEqual(legacy_trade["exits"][0]["quantity"], 10)
        self.assertEqual(legacy_trade["exits"][0]["exit_price"], 130)

    def test_tradebook_page_shows_entry_form_and_existing_records(self) -> None:
        trade = {
            "trade_id": "trade-1",
            "symbol": "AAA",
            "buy_price": 100.5,
            "target_price": 113.5,
            "sector": "Technology",
            "industry": "Software",
            "stop_loss": 94.0,
            "risk_reward_ratio": 2.0,
            "investment_amount": 25000.0,
            "buy_date": "2026-12-03",
            "notes": "Breakout <trend>\nstrong volume; sector is outperforming",
            "screenshot": "trade-1.png",
            "created_at": "2026-12-03T10:00:00+03:00",
        }
        partial_trade = {
            **trade,
            "trade_id": "trade-partial",
            "actual_buy_price": 100,
            "quantity": 10,
            "exited_quantity": 4,
            "remaining_quantity": 6,
            "exit_price": 110,
            "exit_date": "2026-12-04",
            "realized_pnl": 40,
            "return_percent": 4,
            "plan_result": "Partially exited",
            "is_closed": False,
            "exits": [
                {
                    "quantity": 4,
                    "exit_price": 110,
                    "exit_date": "2026-12-04",
                    "plan_result": "Between stop and target",
                    "notes": "Taking partial profit <near resistance>",
                }
            ],
        }
        closed_trade = {
            **trade,
            "trade_id": "trade-2",
            "symbol": "BBB",
            "actual_buy_price": 99,
            "quantity": 10,
            "exit_price": 95,
            "exit_date": "2026-12-10",
            "realized_pnl": -40,
            "return_percent": -4.04,
            "plan_result": "Between stop and target",
        }
        break_even_trade = {
            **trade,
            "trade_id": "trade-3",
            "symbol": "CCC",
            "exit_price": 100.5,
            "realized_pnl": 0.0,
            "return_percent": 0.0,
            "plan_result": "Between stop and target",
        }
        with patch(
            "sector_status.load_tradebook",
            return_value=[trade, partial_trade, closed_trade, break_even_trade],
        ):
            page = tradebook_page()

        page_html = page.body.decode()
        self.assertIn("Record a trade setup", page_html)
        self.assertIn("Trade journal", page_html)
        self.assertIn("trade-card", page_html)
        self.assertIn("trade-card:nth-child(even)", page_html)
        self.assertIn("Trade plan", page_html)
        self.assertIn("Exit &amp; outcome", page_html)
        self.assertIn("outcome-phase", page_html)
        self.assertNotIn("trade-table", page_html)
        self.assertIn("AAA", page_html)
        self.assertIn("Calculated as", page_html)
        self.assertIn('id="notes" name="notes"', page_html)
        self.assertNotIn('name="market_conditions"', page_html)
        self.assertIn("trade-card-phases", page_html)
        self.assertIn("Planned date", page_html)
        self.assertIn("Sector</span>", page_html)
        self.assertIn("Industry</span>", page_html)
        self.assertIn("Shares remaining", page_html)
        self.assertIn("PARTIAL", page_html)
        self.assertIn("Exit notes", page_html)
        self.assertIn("4 shares · ₹110.00", page_html)
        self.assertIn(
            "Taking partial profit &lt;near resistance&gt;", page_html
        )
        self.assertIn("Add another exit", page_html)
        self.assertIn("Notes for this exit", page_html)
        self.assertIn("Breakout &lt;trend&gt;\nstrong volume", page_html)
        self.assertIn("sector is outperforming", page_html)
        self.assertNotIn("Breakout <trend>", page_html)
        self.assertIn("1 : 2", page_html)
        self.assertIn("₹25,000.00", page_html)
        self.assertIn("Record first exit", page_html)
        self.assertIn("-₹40.00", page_html)
        self.assertIn("₹0.00", page_html)
        self.assertIn("CLOSED", page_html)
        self.assertIn("/tradebook-images/trade-1.png", page_html)
        self.assertIn("copy-symbol-button", page_html)
        self.assertIn("navigator.clipboard", page_html)
        self.assertIn("/exits", page_html)


class SectorDetailOrderingTests(unittest.TestCase):
    def test_orders_by_investment_status_then_industry_and_market_cap(self) -> None:
        symbols = [
            "REG_A_SMALL",
            "IGN_B_MID",
            "INV_B_MID",
            "REG_A_LARGE",
            "INV_A_SMALL",
            "IGN_A_SMALL",
            "REG_B_LARGE",
            "INV_A_LARGE",
            "REG_A_MID",
            "IGN_A_LARGE",
        ]
        market_caps = {
            "REG_A_SMALL": "Small Cap",
            "IGN_B_MID": "Mid Cap",
            "INV_B_MID": "Mid Cap",
            "REG_A_LARGE": "Large Cap",
            "INV_A_SMALL": "Small Cap",
            "IGN_A_SMALL": "Small Cap",
            "REG_B_LARGE": "Large Cap",
            "INV_A_LARGE": "Large Cap",
            "REG_A_MID": "Mid Cap",
            "IGN_A_LARGE": "Large Cap",
        }
        details = {
            symbol: {
                "industry": "Industry B" if "_B_" in symbol else "Industry A",
                "name": symbol,
            }
            for symbol in symbols
        }
        summary = {
            "months": [
                {
                    "key": "2026-12",
                    "label": "December 2026",
                    "sectors": [
                        {
                            "name": "FMCG",
                            "symbols": symbols,
                            "weekly_stocks": [
                                {
                                    "label": "Week 1",
                                    "date_range": "Dec 1-7",
                                    "stock_count": len(symbols),
                                    "symbols": symbols,
                                    "market_caps": market_caps,
                                },
                                {
                                    "label": "Week 2",
                                    "date_range": "Dec 8-14",
                                    "stock_count": 2,
                                    "symbols": ["INV_A_LARGE", "REG_A_LARGE"],
                                    "market_caps": market_caps,
                                }
                            ],
                        }
                    ],
                }
            ]
        }
        invested = {
            "INV_A_LARGE",
            "INV_A_SMALL",
            "INV_B_MID",
        }
        ignored = {"IGN_A_LARGE", "IGN_A_SMALL", "IGN_B_MID"}

        with (
            patch("sector_status.build_sector_summary", return_value=summary),
            patch("sector_status.load_stock_details_lookup", return_value=details),
            patch("sector_status.load_stock_notes", return_value={}),
            patch("sector_status.load_stock_ignores", return_value=ignored),
            patch("sector_status.load_stock_investments", return_value=invested),
        ):
            response = sector_detail("2026-12", "FMCG")

        page_html = response.body.decode()
        row_order = re.findall(
            r"<tr class='stock-row[^']*' data-symbol='([^']+)'",
            page_html,
        )
        first_week_symbols = [
            "INV_A_LARGE",
            "INV_A_SMALL",
            "INV_B_MID",
            "REG_A_LARGE",
            "REG_A_MID",
            "REG_A_SMALL",
            "REG_B_LARGE",
            "IGN_A_LARGE",
            "IGN_A_SMALL",
            "IGN_B_MID",
        ]
        expected_symbols = [
            "INV_A_LARGE",
            "REG_A_LARGE",
            "INV_A_SMALL",
            "INV_B_MID",
            "REG_A_MID",
            "REG_A_SMALL",
            "REG_B_LARGE",
            "IGN_A_LARGE",
            "IGN_A_SMALL",
            "IGN_B_MID",
        ]
        self.assertEqual(
            row_order, ["INV_A_LARGE", "REG_A_LARGE"] + first_week_symbols
        )
        copied_symbols = ",".join(expected_symbols)
        self.assertIn(
            f"data-copy-symbol='{copied_symbols}'", page_html
        )
        self.assertFalse(copied_symbols.endswith(","))


class ZerodhaPortfolioTests(unittest.TestCase):
    def _proxy_for_status(self, status: str) -> dict[str, str] | None:
        with tempfile.TemporaryDirectory() as temp_dir:
            credentials_file = Path(temp_dir) / "my_ips.csv"
            with credentials_file.open("w", newline="", encoding="utf-8") as csv_file:
                writer = csv.DictWriter(
                    csv_file,
                    fieldnames=[
                        "brokername",
                        "userid",
                        "password",
                        "hostname",
                        "portno",
                        "status",
                    ],
                )
                writer.writeheader()
                writer.writerow(
                    {
                        "brokername": "zerodha",
                        "userid": "proxy-user",
                        "password": "proxy-password",
                        "hostname": "proxy.example",
                        "portno": "8080",
                        "status": status,
                    }
                )
            with patch(
                "zerodha_session.STATIC_IP_CREDENTIALS_FILE", credentials_file
            ):
                return get_static_ip_proxies()

    def test_dashboard_app_serves_portfolio_and_kite_login_routes(self) -> None:
        app_paths = {
            route.path for route in app.router.routes if hasattr(route, "path")
        }
        session_paths = {route.path for route in zerodha_session_router.routes}

        self.assertIn("/zerodha-portfolio", app_paths)
        self.assertIn("/login", session_paths)
        self.assertIn("/callback", session_paths)

    def test_static_ip_status_selects_proxy_or_direct_connection(self) -> None:
        self.assertIsNone(self._proxy_for_status("inactive"))
        self.assertEqual(
            self._proxy_for_status("active"),
            {
                "http": "http://proxy-user:proxy-password@proxy.example:8080",
                "https": "http://proxy-user:proxy-password@proxy.example:8080",
            },
        )

    def test_callback_exchanges_request_token_using_inactive_mode(self) -> None:
        kite = Mock()
        kite.generate_session.return_value = {"access_token": "access-token"}

        with (
            patch("zerodha_session.load_secrets", return_value=("api-key", "secret")),
            patch("zerodha_session.get_static_ip_proxies", return_value=None),
            patch("zerodha_session.KiteConnect", return_value=kite) as kite_connect,
            patch("zerodha_session.save_access_token") as save_access_token,
        ):
            response = zerodha_callback(
                Mock(query_params={"request_token": "request-token"})
            )

        kite_connect.assert_called_once_with(api_key="api-key", proxies=None)
        self.assertFalse(kite.reqsession.trust_env)
        kite.generate_session.assert_called_once_with(
            "request-token", api_secret="secret"
        )
        save_access_token.assert_called_once_with("access-token")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/")

    def test_callback_exchanges_request_token_using_active_proxy(self) -> None:
        kite = Mock()
        kite.generate_session.return_value = {"access_token": "access-token"}
        proxies = {"http": "http://proxy.example", "https": "http://proxy.example"}

        with (
            patch("zerodha_session.load_secrets", return_value=("api-key", "secret")),
            patch(
                "zerodha_session.get_static_ip_proxies", return_value=proxies
            ),
            patch("zerodha_session.KiteConnect", return_value=kite) as kite_connect,
            patch("zerodha_session.save_access_token"),
        ):
            response = zerodha_callback(
                Mock(query_params={"request_token": "request-token"})
            )

        kite_connect.assert_called_once_with(api_key="api-key", proxies=proxies)
        self.assertFalse(kite.reqsession.trust_env)
        self.assertEqual(response.status_code, 303)

    def test_kite_client_uses_inactive_connection_mode(self) -> None:
        kite = Mock()

        with (
            patch("zerodha_sell.load_secrets", return_value=("api-key", "secret")),
            patch("zerodha_sell.get_todays_access_token", return_value="access-token"),
            patch("zerodha_sell.get_static_ip_proxies", return_value=None),
            patch("zerodha_sell.KiteConnect", return_value=kite) as kite_connect,
        ):
            client = get_kite_client()

        kite_connect.assert_called_once_with(api_key="api-key", proxies=None)
        self.assertFalse(kite.reqsession.trust_env)
        kite.set_access_token.assert_called_once_with("access-token")
        self.assertIs(client, kite)

    def test_kite_client_uses_active_proxy(self) -> None:
        kite = Mock()
        proxies = {"http": "http://proxy.example", "https": "http://proxy.example"}

        with (
            patch("zerodha_sell.load_secrets", return_value=("api-key", "secret")),
            patch("zerodha_sell.get_todays_access_token", return_value="access-token"),
            patch("zerodha_sell.get_static_ip_proxies", return_value=proxies),
            patch("zerodha_sell.KiteConnect", return_value=kite) as kite_connect,
        ):
            client = get_kite_client()

        kite_connect.assert_called_once_with(api_key="api-key", proxies=proxies)
        self.assertFalse(kite.reqsession.trust_env)
        kite.set_access_token.assert_called_once_with("access-token")
        self.assertIs(client, kite)

    def test_portfolio_displays_holdings_from_kite_in_the_sector_app(self) -> None:
        kite = Mock()
        kite.holdings.return_value = [
            {
                "tradingsymbol": "AAA",
                "quantity": 3,
                "t1_quantity": 0,
                "average_price": 12.5,
                "pnl": 7.25,
                "authorised_date": "2026-11-28",
            }
        ]
        with (
            patch("sector_status.get_todays_access_token", return_value="token"),
            patch("sector_status.get_kite_client", return_value=kite),
            patch(
                "sector_status.load_latest_stock_classifications",
                return_value={"AAA": {"sector": "Healthcare"}},
            ),
            patch(
                "sector_status.load_stock_details_lookup",
                return_value={
                    "AAA": {"name": "Acme Health", "industry": "medical devices"}
                },
            ),
        ):
            response = zerodha_portfolio()

        page = response.body.decode()
        self.assertIn("AAA", page)
        self.assertIn("Acme Health", page)
        self.assertIn("Healthcare", page)
        self.assertIn("Medical Devices", page)
        self.assertIn("+₹7.25", page)
        self.assertIn("₹37.50", page)
        self.assertIn("Not provided", page)
        self.assertNotIn("2026-11-28", page)
        self.assertIn("data-copy-symbol='AAA'", page)

    def test_portfolio_redirects_to_login_when_no_daily_token_exists(self) -> None:
        with (
            patch("sector_status.get_todays_access_token", return_value=None),
            patch("sector_status.get_kite_client") as get_kite_client,
        ):
            response = zerodha_portfolio()

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/login")
        get_kite_client.assert_not_called()


class CopySymbolTests(unittest.TestCase):
    def test_copy_button_escapes_symbol_for_html_attributes(self) -> None:
        button = render_copy_button("A'&<")

        self.assertIn("data-copy-symbol='A&#x27;&amp;&lt;'", button)
        self.assertIn("aria-label='Copy A&#x27;&amp;&lt;'", button)

    def test_standalone_portfolio_holding_shows_copy_button(self) -> None:
        row_html = _holding_row({"tradingsymbol": "AAA"})

        self.assertIn("class='copy-symbol-button'", row_html)
        self.assertIn("data-copy-symbol='AAA'", row_html)

    def test_sell_result_shows_copy_button_for_symbol(self) -> None:
        page = _sell_result("Sell completed.", 200, "AAA").body.decode()

        self.assertIn("data-copy-symbol='AAA'", page)
        self.assertIn("class='copy-symbol-status' aria-live='polite'", page)
        self.assertIn("navigator.clipboard.writeText(symbol)", page)


if __name__ == "__main__":
    unittest.main()
