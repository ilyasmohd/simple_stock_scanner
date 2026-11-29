"""Focused tests for monthly sector ranking behavior."""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from sector_status import (
    _render_month,
    build_sector_summary,
    home,
    sector_detail,
    weekly_sector_rankings,
)


class BuildSectorSummaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.csv_path = Path(self.temp_dir.name) / "backtest.csv"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write_csv(self, rows: list[dict[str, str]]) -> None:
        with self.csv_path.open("w", newline="", encoding="utf-8") as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=["Date", "Symbol", "Sector"])
            writer.writeheader()
            writer.writerows(rows)

    def test_ranks_distinct_stocks_and_includes_empty_months(self) -> None:
        self.write_csv(
            [
                {"Date": "05-09-2026 9:30 pm", "Symbol": "aaa", "Sector": "Technology"},
                {"Date": "06-09-2026 9:30 pm", "Symbol": "AAA", "Sector": "Technology"},
                {"Date": "07-09-2026 9:30 pm", "Symbol": "BBB", "Sector": "Technology"},
                {"Date": "08-09-2026 9:30 pm", "Symbol": "CCC", "Sector": "Healthcare"},
                {"Date": "01-11-2026 9:30 pm", "Symbol": "GGG", "Sector": "Healthcare"},
                {"Date": "03-11-2026 9:30 pm", "Symbol": "DDD", "Sector": "Healthcare"},
                {"Date": "04-11-2026 9:30 pm", "Symbol": "EEE", "Sector": "Healthcare"},
                {"Date": "05-11-2026 9:30 pm", "Symbol": "FFF", "Sector": "Technology"},
                {"Date": "08-11-2026 9:30 pm", "Symbol": "HHH", "Sector": "Healthcare"},
                {"Date": "09-11-2026 9:30 pm", "Symbol": "III", "Sector": "Healthcare"},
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
                },
                {
                    "rank": 2,
                    "name": "Technology",
                    "stock_count": 1,
                    "share": 50.0,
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
            "aria-label='Open AAA chart on TradingView'>AAA</a>",
            september_card,
        )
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

        weekly_html = weekly_page.body.decode()
        self.assertIn("Weekly Sector Rankings", weekly_html)
        self.assertIn("Relative size", weekly_html)
        self.assertIn("Healthcare", weekly_html)
        self.assertLess(
            weekly_html.index("weekly-month-2026-11"),
            weekly_html.index("weekly-month-2026-10"),
        )
        self.assertLess(
            weekly_html.index("<h3>Week 3</h3>"),
            weekly_html.index("<h3>Week 2</h3>"),
        )

        with (
            patch("sector_status.build_sector_summary", return_value=summary),
            patch(
                "sector_status.load_industry_lookup",
                return_value={"FFF": "Pharmaceuticals"},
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
        self.assertNotIn("FFF", september_html)
        self.assertIn("<td class='industry-cell'></td>", september_html)
        self.assertIn("Stocks selected in November 2026", november_html)
        self.assertIn("Week 2", november_html)
        self.assertNotIn("GGG", november_html)
        self.assertIn("FFF", november_html)
        self.assertIn("Pharmaceuticals", november_html)
        self.assertIn("<th scope='col'>Symbol</th>", november_html)
        self.assertIn("<th scope='col'>Sector</th>", november_html)
        self.assertIn("<th scope='col'>Industry</th>", november_html)
        self.assertIn(
            "<td class='symbol-code'><a href='https://www.tradingview.com/"
            "chart/?symbol=NSE%3AFFF' target='_blank' rel='noopener noreferrer' "
            "aria-label='Open FFF chart on TradingView'>FFF</a></td>",
            november_html,
        )
        self.assertNotIn("AAA", november_html)
        healthcare_html = november_healthcare_page.body.decode()
        week_two_html = healthcare_html.split("<strong>Week 2</strong>", 1)[1].split(
            "</section>", 1
        )[0]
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


if __name__ == "__main__":
    unittest.main()
