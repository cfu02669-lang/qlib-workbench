import unittest
from unittest.mock import Mock
from types import SimpleNamespace
import numpy as np
import pandas as pd
from minute_backtest import daily_accounting
from strategies.daily_ma_minute import DualMAStrategy

class MinuteAdaptationTest(unittest.TestCase):
    def strategy(self,time,held=0):
        s=DualMAStrategy();s.reset()
        calendar=Mock();calendar.get_freq.return_value='1min';calendar.get_trade_step.return_value=0
        calendar.get_step_time.return_value=(pd.Timestamp(time),pd.Timestamp(time)+pd.Timedelta(seconds=59))
        position=Mock();position.get_stock_list.return_value=['SZ000001'] if held else [];position.get_stock_amount.return_value=held
        position.get_cash.return_value=100000.
        exchange=Mock();exchange.is_stock_tradable.return_value=True;exchange.get_factor.return_value=1.
        exchange.round_amount_by_trade_unit.side_effect=lambda amount,factor:amount;exchange.check_order.return_value=True
        exchange.min_cost=5.;exchange.open_cost=.0005
        s.level_infra={'trade_calendar':calendar};s.common_infra={'trade_account':SimpleNamespace(current_position=position),'trade_exchange':exchange}
        return s,calendar
    def test_daily_signals_exclude_current_session(self):
        s,_=self.strategy('2018-02-01 09:31')
        dates=pd.bdate_range('2017-12-01','2018-02-02');s._daily_history=pd.Series(np.arange(len(dates))+10.,index=dates)
        s._daily_history.loc['2018-02-01':]=999999.
        s.generate_trade_decision();signal=s.signal_log[-1]
        expected=s._daily_history.loc[:'2018-01-31'].iloc[-5:].mean()
        self.assertEqual(signal['short_ma'],expected);self.assertLess(pd.Timestamp(signal['signal_date']),pd.Timestamp('2018-02-01'))
    def test_t_plus_one_blocks_bought_today_then_releases_next_day(self):
        s,calendar=self.strategy('2018-02-01 10:00',held=100)
        s._session=pd.Timestamp('2018-02-01');s._target_long=False;s._sellable=0;s._previous_held=0
        s._signal={'signal_date':'2018-01-31','reference_close':10.}
        decision=s.generate_trade_decision();self.assertEqual(decision.get_decision(),[])
        self.assertIn('T+1',s._signal['blocked_reason'])
        dates=pd.bdate_range('2017-12-01','2018-02-01');s._daily_history=pd.Series(10.,index=dates)
        calendar.get_step_time.return_value=(pd.Timestamp('2018-02-02 09:31'),pd.Timestamp('2018-02-02 09:31:59'))
        decision=s.generate_trade_decision();self.assertEqual(len(decision.get_decision()),1)
        self.assertEqual(decision.get_decision()[0].amount,100)
    def test_daily_summary_uses_equity_and_cumulative_fees(self):
        times=pd.to_datetime(['2018-01-02 09:31','2018-01-02 15:00','2018-01-03 09:31','2018-01-03 15:00'])
        raw=pd.DataFrame({'account':[999,1009,1008,1018],'cash':[899,899,1018,1018],'value':[100,110,0,0],'total_cost':[1,1,2,2],'total_turnover':[100,100,210,210],'return':[0,0,0,0],'cost':[0,0,0,0],'turnover':[.1,0,.1,0]},index=times)
        positions={t:object() for t in times}
        daily,snapshots=daily_accounting(raw,positions,1000.,'',times[0],times[-1])
        self.assertEqual(len(daily),2);self.assertAlmostEqual(np.prod(1+daily['return']-daily['cost']),1.018)
        self.assertAlmostEqual(daily['cost'].iloc[0],.001);self.assertEqual(len(snapshots),2)
        self.assertTrue(daily['bench'].isna().all());self.assertAlmostEqual(daily['turnover'].iloc[1],110/1009)
    def test_auction_does_not_generate_order(self):
        s,_=self.strategy('2018-02-01 09:30');s._daily_history=pd.Series(10.,index=pd.bdate_range('2017-12-01','2018-01-31'))
        self.assertEqual(s.generate_trade_decision().get_decision(),[])

if __name__=='__main__':unittest.main()
