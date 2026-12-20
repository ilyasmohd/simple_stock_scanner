import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import sector_status
from speed_score import compute_speed_score


def make_bars(closes, volume=None):
    closes = np.asarray(closes, dtype=float)
    bars = pd.DataFrame({
        "high": closes * 1.01, "low": closes * 0.99, "close": closes,
        "volume": np.full(len(closes), 1000.0) if volume is None else volume,
    })
    return bars


class SpeedScoreTests(unittest.TestCase):
    def test_strong_volume_backed_uptrend_is_fast(self):
        closes = np.concatenate([np.full(40, 100.0), 100.0 * 1.02 ** np.arange(1, 31)])
        volume = np.concatenate([np.full(65, 1000.0), np.full(5, 2500.0)])
        result = compute_speed_score(make_bars(closes, volume))
        self.assertEqual(result["label"], "Fast")
        self.assertGreaterEqual(result["score"], 70)

    def test_flat_and_falling_stocks_are_slow(self):
        for closes in (np.full(70, 100.0), 100.0 * 0.99 ** np.arange(70)):
            result = compute_speed_score(make_bars(closes))
            self.assertEqual(result["label"], "Slow")
            self.assertLess(result["score"], 40)

    def test_missing_volume_rescales_instead_of_failing(self):
        closes = 100.0 * 1.02 ** np.arange(70)
        result = compute_speed_score(make_bars(closes).drop(columns="volume"))
        self.assertNotIn("rel_volume", result["metrics"])
        self.assertGreaterEqual(result["score"], 70)

    def test_insufficient_or_invalid_data_returns_none(self):
        self.assertIsNone(compute_speed_score(make_bars(np.linspace(100, 110, 20))))
        self.assertIsNone(compute_speed_score(pd.DataFrame({"close": [1.0] * 60})))
        self.assertIsNone(compute_speed_score(None))

    def test_daily_indicator_includes_speed_and_survives_speed_failure(self):
        data = pd.DataFrame({"stock_status": ["BUY"]}, index=pd.to_datetime(["2026-12-18"]))
        data.attrs["base_ohlcv"] = make_bars(100.0 * 1.02 ** np.arange(70))
        with patch("long_indicator.run_for_symbol", return_value=data):
            result = sector_status.daily_indicator("TEST", "NSE")
        self.assertIn("speed_score", result)
        self.assertEqual(result["speed_label"], "Fast")
        with patch("long_indicator.run_for_symbol", return_value=data), \
             patch.object(sector_status, "compute_speed_score", side_effect=ValueError):
            with self.assertLogs(level="ERROR"):
                result = sector_status.daily_indicator("TEST", "NSE")
        self.assertEqual(result["status"], "BUY")
        self.assertNotIn("speed_score", result)


if __name__ == "__main__":
    unittest.main()
