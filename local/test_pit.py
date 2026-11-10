import unittest
from unittest.mock import patch

import pandas as pd

from pit import completed_bars, fixed_strategy_timing


class TimingTests(unittest.TestCase):
    def test_current_and_future_session_signals_fail(self):
        calendar = ['2018-07-05', '2018-07-06', '2018-07-09']
        trades = [{'time': '2018-07-09 09:31'}]
        for day in ('2018-07-09', '2018-07-10'):
            signal = {'trade_date': '2018-07-09', 'signal_date': day}
            self.assertEqual(fixed_strategy_timing([signal], trades, calendar)['status'], 'failed')
        signal['signal_date'] = '2018-07-06'
        self.assertEqual(fixed_strategy_timing([signal], trades, calendar)['status'], 'verified')

    def test_missing_custom_strategy_log_is_incomplete(self):
        result = fixed_strategy_timing([{'signal_date': 'unknown', 'trade_date': '2018-07-09'}], [],
                                       ['2018-07-06', '2018-07-09'])
        self.assertEqual(result['status'], 'incomplete')

    def test_daily_cutoff_in_shanghai_and_forward_expression_blocked(self):
        with patch('qlib.data.D') as provider:
            completed_bars(['SH601857'], ['$close'], start_time='2018-07-04',
                           as_of='2018-07-05T06:59:59Z')
            self.assertEqual(provider.features.call_args.kwargs['end_time'], pd.Timestamp('2018-07-04'))
        with self.assertRaises(ValueError):
            completed_bars(['SH601857'], ['Ref($close,-1)'], start_time='2018-07-04',
                           as_of='2018-07-05 15:00')


if __name__ == '__main__':
    unittest.main()


