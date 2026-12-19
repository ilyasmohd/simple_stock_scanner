import base64
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook

import sector_status


PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nexample").decode("ascii")


class TradeScreenshotTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.workbook = Path(self.directory.name) / "data.xlsx"
        self.images = Path(self.directory.name) / "images"
        self.images.mkdir()
        Workbook().save(self.workbook)
        trade = sector_status.TradeRecordCreate(
            symbol="TEST", buy_price=100, target_price=120, sector="Sector",
            industry="Industry", stop_loss=90, investment_amount=100,
            buy_date=date(2026, 1, 1),
        )
        self.trade_id = sector_status.save_trade_record(
            trade, self.workbook, self.images
        )["trade_id"]

    def test_attach_to_existing_record(self):
        filename = sector_status.add_trade_screenshot(
            self.trade_id, PNG, self.workbook, self.images
        )
        self.assertEqual((self.images / filename).read_bytes(), base64.b64decode(PNG))
        trade = sector_status.load_tradebook(self.workbook)[0]
        self.assertEqual(trade["screenshot"], filename)
        self.assertIn("Chart setup", sector_status._render_tradebook_row(trade))
        with self.assertRaises(sector_status.TradeScreenshotExistsError):
            sector_status.add_trade_screenshot(self.trade_id, PNG, self.workbook, self.images)

    def test_missing_trade_and_invalid_image_do_not_change_files(self):
        before = set(self.images.iterdir())
        with self.assertRaises(sector_status.TradeRecordNotFoundError):
            sector_status.add_trade_screenshot("missing", PNG, self.workbook, self.images)
        with self.assertRaises(sector_status.TradeRecordValidationError):
            sector_status.add_trade_screenshot(self.trade_id, "not base64", self.workbook, self.images)
        self.assertEqual(set(self.images.iterdir()), before)
        trade = sector_status.load_tradebook(self.workbook)[0]
        self.assertEqual(trade["screenshot"], "")
        page = sector_status._render_tradebook_row(trade)
        self.assertIn("Add screenshot", page)
        self.assertIn("Capture chart", page)
        self.assertIn("https://www.tradingview.com/chart/?symbol=NSE%3ATEST", page)

    def test_failed_workbook_save_does_not_leave_new_image(self):
        before = set(self.images.iterdir())
        with patch.object(sector_status.os, "replace", side_effect=OSError("locked")):
            with self.assertRaises(OSError):
                sector_status.add_trade_screenshot(self.trade_id, PNG, self.workbook, self.images)
        self.assertEqual(set(self.images.iterdir()), before)
        self.assertEqual(sector_status.load_tradebook(self.workbook)[0]["screenshot"], "")


if __name__ == "__main__":
    unittest.main()
