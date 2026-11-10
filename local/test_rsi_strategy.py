import unittest
from unittest.mock import patch,PropertyMock
from types import SimpleNamespace
import numpy as np
import pandas as pd
from strategies.rsi_wilder import wilder_average,wilder_rsi,rsi_signal_table,RSIStrategy


def reference(close,n,start,end,low=30,high=70,rule='overbought',weight=1):
    delta=pd.Series(close).diff().to_numpy();avg=[]
    for a in [np.maximum(delta,0),np.maximum(-delta,0)]:
        state=None;seed=[];out=[]
        for value in a:
            if np.isnan(value):state=None;seed=[];out.append(np.nan)
            elif state is None:
                seed.append(value)
                if len(seed)==n:state=sum(seed)/n
                out.append(np.nan if state is None else state)
            else:state=(state*(n-1)+value)/n;out.append(state)
        avg.append(np.array(out))
    den=avg[0]+avg[1]
    with np.errstate(divide='ignore',invalid='ignore'):r=np.where(den==0,50,100*avg[0]/den)
    dates=close.index;active=False;records=[]
    for i,day in enumerate(dates):
        if not pd.Timestamp(start)<=day<=pd.Timestamp(end):continue
        buy=i>0 and r[i-1]<=low and r[i]>low
        sell=i>0 and r[i-1]>=(high if rule=='overbought' else 50) and r[i]<(high if rule=='overbought' else 50)
        action='hold';target=np.nan
        if sell:action='sell';target=0.;active=False
        elif buy and not active:action='buy';target=weight;active=True
        records.append((day,r[i],action,target))
    return records


class RSITranslationTest(unittest.TestCase):
    def test_wilder_known_seed_and_flat_edges(self):
        close=[44.34,44.09,44.15,43.61,44.33,44.83,45.10,45.42,45.84,46.08,45.89,46.03,45.61,46.28,46.28,46.0]
        r=wilder_rsi(close)
        self.assertTrue(r.iloc[:14].isna().all());self.assertAlmostEqual(r.iloc[14],70.46413502109705)
        for seq,value in [(np.arange(20),100),(np.arange(20)[::-1],0),(np.ones(20),50)]:
            self.assertTrue(wilder_rsi(seq).iloc[14:].eq(value).all())
        with self.assertRaises(ValueError):wilder_average([1,np.inf],14)

    def test_gap_resets_full_seed(self):
        close=pd.Series(list(range(20))+[np.nan]+list(range(30,50)),dtype=float)
        r=wilder_rsi(close)
        self.assertTrue(r.iloc[20:35].isna().all());self.assertEqual(r.iloc[35],100)

    def test_all_signals_match_independent_reference_both_exits(self):
        dates=pd.bdate_range('2017-01-01',periods=700);rng=np.random.default_rng(12)
        close=pd.Series(100+np.cumsum(rng.normal(0,2,len(dates))),index=dates);close.iloc[320]=np.nan
        for rule in ['overbought','midline']:
            for n in [2,7,14,21]:
                start,end=dates[70],dates[-1]
                expected=reference(close,n,start,end,rule=rule,weight=.8)
                actual=rsi_signal_table(close,start,end,n,exit_rule=rule,max_weight=.8)
                np.testing.assert_allclose(actual.rsi,[r[1] for r in expected],rtol=1e-12,equal_nan=True)
                self.assertEqual(actual.signal.tolist(),[r[2] for r in expected])
                np.testing.assert_allclose(actual.target_weight,[r[3] for r in expected],equal_nan=True)

    def test_exact_crossings_sell_priority_and_no_warmup_intent(self):
        dates=pd.bdate_range('2020-01-01',periods=14);close=pd.Series(100.,index=dates)
        values=pd.Series([20,30,31,45,29,30,31,70,70,69,80,70,30,31],index=dates,dtype=float)
        with patch('strategies.rsi_wilder.wilder_rsi',return_value=values):
            a=rsi_signal_table(close,dates[3],dates[-1])
        self.assertEqual(a.loc[dates[3],'signal'],'hold')
        self.assertEqual(a.loc[dates[5],'signal'],'hold')
        self.assertEqual(a.loc[dates[6],'signal'],'buy')
        self.assertEqual(a.loc[dates[8],'signal'],'hold')
        self.assertEqual(a.loc[dates[9],'signal'],'sell')
        self.assertEqual(a.loc[dates[11],'signal'],'hold')
        self.assertEqual(a.loc[dates[13],'signal'],'buy')

    def test_prefix_causality_and_warmup_anchor_matters(self):
        dates=pd.bdate_range('2020-01-01',periods=140)
        close=pd.Series(100+np.sin(np.arange(140)/3)*8,index=dates)
        a=rsi_signal_table(close,dates[20],dates[-1])
        changed=close.copy();changed.iloc[100:]*=100
        b=rsi_signal_table(changed,dates[20],dates[-1])
        pd.testing.assert_frame_equal(a.loc[:dates[99]],b.loc[:dates[99]])
        alternate=rsi_signal_table(close.iloc[5:],dates[20],dates[-1])
        self.assertGreater(float((a.rsi-alternate.rsi).abs().max()),0)

    def test_pending_buy_retry_cancel_and_partial_fill_no_topup(self):
        dates=pd.bdate_range('2020-01-01',periods=7)
        strategy=RSIStrategy(max_weight=.5);strategy._calendar=dates
        strategy._signals=pd.DataFrame({'rsi':[35,40,65,30,40,55],
           'signal':['buy','hold','sell','buy','hold','sell'],
           'target_weight':[.5,np.nan,0.,.5,np.nan,0.],
           'exit_reason':['','','rule_exit','','','rule_exit']},index=dates[:-1])
        step={'value':1};held={'value':0.};tradable={'value':False}
        calendar=SimpleNamespace(get_freq=lambda:'day',get_trade_step=lambda:step['value'],get_step_time=lambda k:(dates[k],dates[k]))
        pos=SimpleNamespace(get_stock_list=lambda:['SH601857'] if held['value'] else [],get_stock_amount=lambda code:held['value'],get_cash=lambda:100000.)
        exchange=SimpleNamespace(is_stock_tradable=lambda **k:tradable['value'],get_deal_price=lambda **k:110.,get_factor=lambda **k:1.,open_cost=.0005,min_cost=5.,round_amount_by_trade_unit=lambda a,f:np.floor(a*f/100)*100/f,check_order=lambda order:True)
        with patch.object(RSIStrategy,'trade_calendar',new_callable=PropertyMock,return_value=calendar),patch.object(RSIStrategy,'trade_position',new_callable=PropertyMock,return_value=pos),patch.object(RSIStrategy,'trade_exchange',new_callable=PropertyMock,return_value=exchange),patch('strategies.rsi_wilder.TradeDecisionWO',side_effect=lambda orders, _:orders):
            self.assertEqual(strategy.generate_trade_decision(),[]);self.assertEqual(strategy._pending,.5)
            step['value']=2;tradable['value']=True;order=strategy.generate_trade_decision()[0]
            self.assertEqual(order.amount,400) # Actual next-open sizing, budget includes fees.
            step['value']=3 # Still unfilled, sell cancels the pending buy.
            self.assertEqual(strategy.generate_trade_decision(),[]);self.assertIsNone(strategy._pending)
            step['value']=4;self.assertEqual(len(strategy.generate_trade_decision()),1)
            held['value']=33.3;step['value']=5
            self.assertEqual(strategy.generate_trade_decision(),[]);self.assertIsNone(strategy._pending)
            step['value']=6;order=strategy.generate_trade_decision()[0];self.assertEqual(order.amount,33.3)

if __name__=='__main__':unittest.main()
