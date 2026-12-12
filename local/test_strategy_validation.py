"""Regression checks for the Qlib-integrated Daru validation engine."""
from pathlib import Path
import tempfile
import unittest

import pandas as pd

from strategy_validation import engine, portfolio_report


class StrategyValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bt = engine()

    def test_oos2_uses_configured_per_leg_length(self):
        initial = self.bt.ORIGINAL_OOS
        with self.bt.with_config(self.bt.Config(use_oos2=True, oos_candles=120)):
            self.assertEqual(self.bt.OOS_CANDLES, 120)
            self.assertEqual(self.bt.ORIGINAL_OOS, 60)
        self.assertEqual(self.bt.ORIGINAL_OOS, initial)

    def test_panel_accepts_weekends_only_when_calendar_admits_them(self):
        from backtester.panel import PanelGapError, load_panel

        times = [1736492400, 1736751600, 1736838000]
        frame = pd.DataFrame({"time": times, "open": 10, "high": 11, "low": 9, "close": 10})
        with tempfile.TemporaryDirectory() as directory:
            paths = {asset: Path(directory, asset + ".csv") for asset in ("A", "B")}
            for path in paths.values():
                frame.to_csv(path, index=False)
            with self.assertRaises(PanelGapError):
                load_panel(paths)
            self.assertEqual(load_panel(paths, expected_times=times).times.tolist(), times)
            frame.drop(index=1).to_csv(paths["B"], index=False)
            with self.assertRaises(PanelGapError) as failure:
                load_panel(paths, expected_times=times)
            self.assertEqual(failure.exception.ts, times[1])

    def test_candidates_cannot_be_silently_intersected(self):
        dates = pd.date_range("2020-01-01", periods=8)
        first = pd.Series(0.01, index=dates, name="first")
        second = pd.Series(0.02, index=dates + pd.Timedelta(days=1), name="second")
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                portfolio_report([first, second], {"development_end": "2020-01-04", "folds": 4}, Path(directory))
            self.assertFalse(Path(directory, "net_returns.csv").exists())


if __name__ == "__main__":
    unittest.main()
