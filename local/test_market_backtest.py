import copy,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
import pandas as pd
from qlib.strategy.base import BaseStrategy
from qlib.backtest.decision import Order
from market_backtest import cap_orders,historical_universe,override_single_strategy
from daily_source import DailyFeatureProvider
from market_data import MarketFeatureProvider,prepare_market_data

class MarketModeTests(unittest.TestCase):
    def exchange(self):return SimpleNamespace(get_deal_price=lambda **k:10.,get_factor=lambda **k:1.,min_cost=5.,open_cost=0.,round_amount_by_trade_unit=lambda a,f:np.floor(a/100)*100)
    def position(self,cash=10000,held=None):
        held=held or {}
        return SimpleNamespace(get_stock_list=lambda:list(held),get_stock_amount=lambda c:held.get(c,0),get_cash=lambda:cash,calculate_value=lambda:cash+sum(held.values())*10)
    def order(self,c,side=Order.BUY,amount=10000):return Order(stock_id=c,amount=amount,start_time='2020-01-02',end_time='2020-01-02',direction=side)
    def test_one_account_budget_and_holding_limit(self):
        codes=['SH600001','SH600002','SH600003'];out=cap_orders([self.order(c) for c in codes],self.position(),self.exchange(),None,None,set(codes),2,.2,dict.fromkeys(codes,10.))
        self.assertEqual(len(out),2);self.assertLessEqual(sum(o.amount*10+5 for o in out),10000);self.assertTrue(all(o.amount*10<=2000 for o in out))
    def test_no_future_listing_buy(self):
        orders=cap_orders([self.order('SH600001')],self.position(),self.exchange(),None,None,set(),5,.2,{'SH600001':10})
        self.assertEqual(orders,[])
    def test_sells_do_not_create_planning_cash_or_slots(self):
        orders=cap_orders([self.order('SH600002'),self.order('SH600001',Order.SELL,100)],self.position(0,{'SH600001':100}),self.exchange(),None,None,{'SH600001','SH600002'},1,1.,{'SH600001':10,'SH600002':10})
        self.assertEqual(len(orders),1);self.assertEqual(orders[0].direction,Order.SELL)
    def test_daily_historical_universe_includes_exited_not_future(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'instruments').mkdir();(root/'instruments/all.txt').write_text('SH600001\t2010-01-01\t2019-12-31\nSH600002\t2025-01-01\t2026-01-01\n')
            self.assertEqual(set(historical_universe(root,'2018-01-01','2018-12-31')),{'SH600001'})
    def test_constructor_override_and_unsupported_code(self):
        class Good(BaseStrategy):
            def __init__(self,stock='SH600000',**kw):self.stock=stock;super().__init__(**kw)
        self.assertEqual(override_single_strategy(Good,{'stock':'SH600000'},'SZ000001')[0].stock,'SZ000001')
        class Bad(BaseStrategy):pass
        with self.assertRaisesRegex(ValueError,'stock'):override_single_strategy(Bad,{},'SZ000001')
    def test_custom_code_is_executed_per_symbol_with_cached_history(self):
        import market_backtest as module
        from qlib.backtest.decision import TradeDecisionWO
        class Custom(BaseStrategy):
            def __init__(self,stock,**kw):self.stock=stock;self.signal_log=[];self.calls=0;super().__init__(**kw)
            def generate_trade_decision(self,execute_result=None):
                self.calls+=1
                history=module.D.features([self.stock],['$close'],start_time='2020-01-01',end_time='2020-01-02')
                self.signal_log.append({'trade_date':'2020-01-03','signal_date':'2020-01-02'})
                return TradeDecisionWO([Order(stock_id=self.stock,amount=1000,start_time='2020-01-03',end_time='2020-01-03',direction=Order.BUY)],self)
        codes=['SH600001','SH600002','SH600003'];dates=pd.date_range('2020-01-01',periods=3)
        strategy=module.MarketStrategy(Custom,{},dict.fromkeys(codes,('2020-01-01','2020-12-31')),'2020-01-01','2020-01-03','2020-01-10',2,.2)
        strategy.calendar=dates;strategy._close=pd.DataFrame(10.,index=dates,columns=codes)
        strategy.reset(level_infra={'trade_calendar':SimpleNamespace(get_step_time=lambda:(dates[-1],dates[-1]))},common_infra={'trade_account':SimpleNamespace(current_position=self.position()),'trade_exchange':self.exchange()})
        fake=SimpleNamespace(features=lambda *a,**k:(_ for _ in ()).throw(AssertionError('uncached read')))
        with patch.object(module,'D',fake):decision=strategy.generate_trade_decision()
        self.assertEqual(len(decision.get_decision()),2);self.assertEqual(len(strategy.children),3)
        self.assertTrue(all(child.calls==1 for child in strategy.children.values()))
        self.assertEqual({x['symbol'] for x in strategy.signal_log},{o.stock_id for o in decision.get_decision()})

    def test_missing_terminal_coverage_cannot_leave_stale_market_equity(self):
        import market_backtest as module
        dates=pd.date_range('2020-01-01',periods=3)
        strategy=module.MarketStrategy(BaseStrategy,{}, {'SH600001':('2010-01-01','2020-01-02')},'2020-01-01','2020-01-01','2020-01-05')
        strategy.calendar=dates;strategy._close=pd.DataFrame({'SH600001':[10.,10.,np.nan]},index=dates)
        strategy.reset(level_infra={'trade_calendar':SimpleNamespace(get_step_time=lambda:(dates[-1],dates[-1]))},common_infra={'trade_account':SimpleNamespace(current_position=self.position(0,{'SH600001':100})),'trade_exchange':self.exchange()})
        with self.assertRaisesRegex(ValueError,'缺少可靠'):strategy.generate_trade_decision()

    def test_shared_cache_preserves_adjustment_and_suspension_formula(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);path=root/'2020.parquet';days=['2020-01-02','2020-01-03','2020-01-06']
            pd.DataFrame({'code':['000001']*3,'day':days,'source':['existing']*3,'open':[10.,10.,11.],'high':[10.,10.,11.],'low':[10.,10.,11.],'close':[10.,10.,11.],'volume':[100,0,100],'amount':[1000,0,1100],'existing_factor':[2.,2.,2.]}).to_parquet(path,index=False)
            st=path.stat();meta={'source_root':str(root),'first_day':days[0],'last_day':days[-1],'partitions':{'2020':{'path':str(path),'size':st.st_size,'mtime_ns':st.st_mtime_ns}},'price_sources':['existing'],'feature_provider':{'class':'DailyFeatureProvider'}}
            with patch('market_data.source_status',return_value=meta):prepare_market_data(root,['SZ000001'])
            calendar=pd.DatetimeIndex(pd.to_datetime(days));spans={'SZ000001':(calendar[0],calendar[-1])}
            a=DailyFeatureProvider()._stock(meta,calendar,spans,'SZ000001',2020,2020);b=MarketFeatureProvider()._stock(meta,calendar,spans,'SZ000001',2020,2020)
            pd.testing.assert_frame_equal(a,b);self.assertTrue(pd.isna(b.iloc[1].close));self.assertEqual(b.iloc[2].prev_close,20.)

if __name__=='__main__':unittest.main()
