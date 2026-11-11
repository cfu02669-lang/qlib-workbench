import copy,unittest
from unittest.mock import patch
from types import SimpleNamespace
import numpy as np
import pandas as pd
from qlib.backtest.decision import Order
from qlib.backtest.account import Account
from qlib.backtest.exchange import Exchange
from safe_execution import BigQuantExchange,SafeSimulatorExecutor,safe_exchange_kwargs,configure_execution


class SourceLimitExecutionTest(unittest.TestCase):
    def limits(self,upper=11.,lower=9.,open_=10.,close=10.,factor=1.,buy='open',sell='open'):
        index=pd.MultiIndex.from_tuples([('SH600000',pd.Timestamp('2020-01-02'))],names=['instrument','datetime'])
        ex=BigQuantExchange.__new__(BigQuantExchange)
        ex.quote_df=pd.DataFrame({'$open':[open_*factor],'$close':[close*factor],'$factor':[factor]},index=index)
        ex.buy_price='$'+buy;ex.sell_price='$'+sell
        ex._limit_rows=pd.DataFrame({'upper_limit':[upper],'lower_limit':[lower]},index=index)
        ex._update_limit(.095)
        return ex.quote_df.iloc[0]

    def test_open_limit_does_not_use_same_day_close(self):
        row=self.limits(open_=10.,close=11.)
        self.assertFalse(row.limit_buy);self.assertFalse(row.limit_sell)

    def test_actual_five_percent_limit_blocks_buy_only(self):
        row=self.limits(upper=10.5,lower=9.5,open_=10.5,close=10.5)
        self.assertTrue(row.limit_buy);self.assertFalse(row.limit_sell)

    def test_actual_twenty_percent_board_allows_ten_percent_move(self):
        row=self.limits(upper=12.,lower=8.,open_=11.,close=11.)
        self.assertFalse(row.limit_buy);self.assertFalse(row.limit_sell)

    def test_lower_limit_blocks_sell_only(self):
        row=self.limits(upper=13.,lower=7.,open_=7.,close=7.)
        self.assertFalse(row.limit_buy);self.assertTrue(row.limit_sell)

    def test_adjustment_factor_and_tick_tolerance(self):
        row=self.limits(upper=10.5,lower=9.5,open_=10.499999,close=10.5,factor=8.374)
        self.assertTrue(row.limit_buy);self.assertFalse(row.limit_sell)

    def test_unknown_or_invalid_limits_block_both_sides(self):
        for upper,lower in [(np.nan,np.nan),(0.,0.),(9.,10.)]:
            row=self.limits(upper=upper,lower=lower)
            self.assertTrue(row.limit_buy);self.assertTrue(row.limit_sell)

    def test_direct_archived_ticker_reads_reject_instead_of_silent_empty(self):
        from pathlib import Path
        from daily_source import DailyFeatureProvider
        provider=DailyFeatureProvider()
        root=(Path('.'),{'database_id':'bigquant'},pd.to_datetime(['2020-01-02']),{})
        with patch.object(provider,'_root',return_value=root):
            for code in ['SZ000022','SZ000043','SH601313','000022.SZ']:
                with self.assertRaisesRegex(ValueError,'resolve_symbol_as_of'):
                    provider.feature(code,'$close',0,0,'day')

    def test_out_of_range_execution_price_cannot_fill(self):
        row=self.limits(open_=12.,close=12.)
        self.assertTrue(row.limit_buy);self.assertTrue(row.limit_sell)

    def test_legacy_configuration_unchanged(self):
        options={'deal_price':'open','limit_threshold':.095}
        with patch('safe_execution.source_status',return_value={'database_id':'legacy_three'}):
            self.assertEqual(safe_exchange_kwargs('test','2020-01-01','2020-01-02',options),options)

    def test_portfolio_receives_shared_exchange_and_executor(self):
        config={'backtest':{'start_time':'2020-01-01','end_time':'2020-02-01','exchange_kwargs':{'deal_price':'close','codes':['SH600000']}}}
        with patch('safe_execution.source_status',return_value={'database_id':'bigquant'}):
            receipt=configure_execution('.',config)
            self.assertTrue(receipt['applied'])
            self.assertEqual(config['executor']['class'],'SafeSimulatorExecutor')
            nested=config['backtest']['exchange_kwargs']['exchange']['kwargs']
            self.assertEqual(nested['codes'],['SH600000'])
            self.assertEqual(nested['deal_price'],'close')
            configure_execution('.',config)
            self.assertEqual(nested,config['backtest']['exchange_kwargs']['exchange']['kwargs'])


class PositionSafetyTest(unittest.TestCase):
    def exchange(self):
        ex=BigQuantExchange.__new__(BigQuantExchange)
        ex._delist_dates={};ex._session_day=None;ex._session_position=None;ex._available={}
        ex.check_order=lambda order:True
        def trade_info(order,position,dealt):
            order.deal_amount=order.amount;return 10.,order.amount*10.,0.
        ex._calc_trade_info_by_order=trade_info
        return ex

    def account(self):
        return Account(init_cash=100000,position_dict={'SH600000':{'amount':100.,'price':10.}},port_metr_enabled=False)

    def order(self,direction,amount=100.,day='2020-01-02'):
        return Order('SH600000',amount,direction,pd.Timestamp(day),pd.Timestamp(day)+pd.Timedelta(hours=23))

    def test_same_day_purchase_not_available_for_sale(self):
        ex=self.exchange();account=self.account()
        ex.deal_order(self.order(Order.BUY),trade_account=account)
        sell=self.order(Order.SELL,200.)
        ex.deal_order(sell,trade_account=account)
        self.assertEqual(sell.amount,200.)
        self.assertEqual(sell.deal_amount,100.)
        self.assertEqual(account.current_position.get_stock_amount('SH600000'),100.)
        blocked=self.order(Order.SELL)
        ex.deal_order(blocked,trade_account=account)
        self.assertEqual(blocked.deal_amount,0.)
        next_day=self.order(Order.SELL,day='2020-01-03')
        ex.deal_order(next_day,trade_account=account)
        self.assertEqual(next_day.deal_amount,100.)

    def test_planning_simulation_does_not_consume_real_inventory(self):
        ex=self.exchange();account=self.account();position=copy.deepcopy(account.current_position)
        ex.deal_order(self.order(Order.SELL),position=position)
        order=self.order(Order.SELL)
        ex.deal_order(order,trade_account=account)
        self.assertEqual(order.deal_amount,100.)

    def test_unresolved_terminal_position_stops_instead_of_being_fabricated(self):
        ex=self.exchange();account=self.account();ex._delist_dates={'SH600000':pd.Timestamp('2020-01-03')}
        ex.assert_terminal_positions(account.current_position,'2020-01-02')
        with self.assertRaisesRegex(ValueError,'退市持仓缺少'):
            ex.assert_terminal_positions(account.current_position,'2020-01-03')
        self.assertEqual(account.current_position.calculate_stock_value(),1000.)
        self.assertEqual(account.current_position.get_stock_amount('SH600000'),100.)

    def test_cash_only_position_passes_delisting_guard(self):
        ex=self.exchange();account=Account(init_cash=100000,port_metr_enabled=False)
        ex._delist_dates={'SH600000':pd.Timestamp('2020-01-03')}
        ex.assert_terminal_positions(account.current_position,'2020-01-03')


if __name__=='__main__':unittest.main()
