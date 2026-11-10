import unittest

import numpy as np
import pandas as pd

from minute_source import (
    BAD_OHLC, CONFLICT, FACTOR_CONFLICT, INCOMPLETE, NO_TRADES,
    aggregate_quotes, clean_minute_rows, clean_quotes,
)


class MinuteQualityTest(unittest.TestCase):
    def frame(self):
        morning = pd.date_range('2018-01-02 09:30', '2018-01-02 11:30', freq='min')
        afternoon = pd.date_range('2018-01-02 13:01', '2018-01-02 15:00', freq='min')
        index = morning.append(afternoon).append(pd.DatetimeIndex(['2018-01-02 15:05']))
        frame = pd.DataFrame({
            'raw_open': 10., 'raw_high': 10., 'raw_low': 10., 'raw_close': 10.,
            'raw_volume': 100., 'raw_amount': 1000., 'factor': 2.,
        }, index=index)
        return frame

    def test_adjustment_and_original_turnover(self):
        row = clean_quotes(self.frame()).iloc[0]
        self.assertEqual((row.close, row.volume, row.amount), (20, 50, 1000))

    def test_daily_excludes_after_hours(self):
        daily = aggregate_quotes(clean_quotes(self.frame()), 'day').iloc[0]
        self.assertEqual(daily.volume, 241 * 50)
        self.assertEqual(daily.missing_minutes, 0)

    def test_five_minute_keeps_auction_and_after_hours_separate(self):
        five = aggregate_quotes(clean_quotes(self.frame(), minute=True), '5min')
        self.assertEqual(five.index[0].strftime('%H:%M'), '09:30')
        self.assertEqual(five.index[1].strftime('%H:%M'), '09:35')
        self.assertEqual(five.index[-1].strftime('%H:%M'), '15:05')
        self.assertEqual(five.iloc[[0, 1, -1]].tradable.tolist(), [0, 1, 0])

    def test_missing_factor_does_not_become_one(self):
        frame = self.frame()
        frame.loc[frame.index[1], 'factor'] = np.nan
        clean = clean_quotes(frame)
        self.assertTrue(pd.isna(clean.iloc[1].close))
        self.assertEqual(clean.iloc[1].tradable, 0)
        self.assertTrue(pd.isna(aggregate_quotes(clean, 'day').iloc[0].close))

    def test_zero_and_invalid_ohlc_are_not_tradable(self):
        frame = self.frame()
        frame.loc[frame.index[0], 'raw_close'] = 0
        frame.loc[frame.index[1], 'raw_open'] = 11
        clean = clean_quotes(frame)
        self.assertTrue(clean.iloc[:2].close.isna().all())
        self.assertEqual(clean.iloc[:2].tradable.tolist(), [0, 0])
        self.assertTrue(int(clean.iloc[1].quality) & BAD_OHLC)

    def test_zero_volume_day_has_no_placeholder_price(self):
        frame = self.frame()
        frame[['raw_volume', 'raw_amount']] = 0.
        clean = clean_quotes(frame)
        self.assertEqual(clean.iloc[0].tradable, 0)
        self.assertTrue(pd.isna(clean.iloc[0].vwap))
        daily = aggregate_quotes(clean, 'day').iloc[0]
        self.assertEqual(daily.volume, 0)
        self.assertTrue(pd.isna(daily.close))
        self.assertTrue(int(daily.quality) & NO_TRADES)

    def test_missing_minute_is_not_aggregated_as_complete(self):
        frame = self.frame()
        clean = clean_quotes(frame.drop(frame.index[1]))
        five = aggregate_quotes(clean, '5min').iloc[1]
        self.assertTrue(pd.isna(five.close))
        self.assertEqual(five.missing_minutes, 1)
        self.assertTrue(int(five.quality) & INCOMPLETE)
        self.assertTrue(pd.isna(aggregate_quotes(clean, 'day').iloc[0].close))

    def test_conflicting_keys_and_identical_duplicates(self):
        original = self.frame().rename_axis('datetime').reset_index()
        modified = original.iloc[[1]].assign(raw_open=9., raw_low=9.)
        data = pd.concat([original.iloc[[2]], original, modified], ignore_index=True)
        clean, stats = clean_minute_rows(data)
        self.assertTrue(clean.index.is_monotonic_increasing and clean.index.is_unique)
        self.assertEqual(stats['identical_duplicate_rows_removed'], 1)
        self.assertEqual(stats['conflicting_timestamps_isolated'], 1)
        self.assertTrue(int(clean.iloc[1].quality) & CONFLICT)
        self.assertTrue(pd.isna(clean.iloc[1].close))

    def test_intraday_factor_conflict_rejects_both_values(self):
        original = self.frame().rename_axis('datetime').reset_index()
        original.loc[1, 'factor'] = 3.
        clean, _ = clean_minute_rows(original)
        self.assertTrue(clean.close.isna().all())
        self.assertTrue(((clean.quality.astype(int) & FACTOR_CONFLICT) > 0).all())

    def test_zero_volume_placeholder_does_not_move_traded_ohlc(self):
        frame = self.frame()
        frame.loc[frame.index[1], ['raw_open', 'raw_high', 'raw_low', 'raw_close', 'raw_volume', 'raw_amount']] = [999, 999, 999, 999, 0, 0]
        clean = clean_quotes(frame)
        self.assertEqual(aggregate_quotes(clean, 'day').iloc[0].high, 20)
        self.assertEqual(aggregate_quotes(clean, '5min').iloc[1].open, 20)


if __name__ == '__main__':
    unittest.main()

