"""Executable strategy, causality, resource bounds, and incremental-accounting checks."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import numpy as np
from qlib.backtest.decision import Order

import binance_strategy as code
import binance_online as online
import binance_futures_backtest as futures
from test_binance_futures import config, market, RULES
from test_binance_online import Venue


def sample(n=256):
    rng=np.random.default_rng(42)
    prices=100*np.exp(np.cumsum(rng.normal(0,.002,n)))
    return {'bars':[{'time':i*60000,'close_time':(i+1)*60000-1,'close':float(p)} for i,p in enumerate(prices)],
            'equity':10000,'wallet':10000,'position_qty':0,'max_notional':200,'fee_rate':.0005,'slippage_bps':2}


class StrategyTests(unittest.TestCase):
    def test_ai_grid_trains_and_unchanged_grid_keeps_quantity(self):
        template=code.templates()['templates'][0]['code'];program=code.Program(template)
        ctx=sample();first=program.run(ctx,{})
        self.assertEqual(first['metrics']['train_samples'],160)
        self.assertTrue(-1<=first['target']<=1)
        second=program.run(ctx,first['state'])
        self.assertIsNone(second['target'])
        self.assertEqual(first['metrics'],second['metrics'])
    def test_drawdown_stop_is_persistent_and_flattens(self):
        program=code.Program(code.templates()['templates'][0]['code']);ctx=sample()
        ctx['equity']=8900
        out=program.run(ctx,{'peak_equity':10000})
        self.assertEqual(out['target'],0);self.assertTrue(out['state']['halted'])
        ctx['equity']=11000
        self.assertEqual(program.run(ctx,out['state'])['target'],0)
    def test_causal_context_rounds_both_paths_identically_and_excludes_unpassed_data(self):
        bars=Venue().make_bars(0,list(np.linspace(90,100,40)))
        settings={'history_bars':32,'symbol':'BTCUSDT','interval':'1m'}
        ctx=code.context(bars[:35],settings,equity=10000)
        self.assertEqual(len(ctx['bars']),32)
        self.assertEqual(ctx['bars'][-1]['close_time'],bars[34][6])
        self.assertEqual(ctx['bars'][-1]['close'],float(np.float32(bars[34][4])))
        bars[35][4]='9999999'
        self.assertEqual(ctx,code.context(bars[:35],settings,equity=10000))
    def test_no_file_network_reflection_import_or_eval_capability(self):
        snippets=['import os\ndef on_bar(c,s): return {}',
                  'def on_bar(c,s): return {"target": open("private/binance.json").read()}',
                  'def on_bar(c,s): return {"target": np.load("private/binance.json")}',
                  'def on_bar(c,s): return {"target": c.__class__}',
                  'def on_bar(c,s): return {"target": eval("1+1")}',
                  'def on_bar(c,s): return {"target": getattr(c,"get")("secret")}',
                  'def on_bar(c,s):\n while True: pass']
        for source in snippets:
            with self.subTest(source=source):
                with self.assertRaises(ValueError):code.Program(source).run({}, {})
    def test_resource_and_output_guards(self):
        for source in ['def on_bar(c,s):\n x=list(range(100000))\n return {}',
                       'def on_bar(c,s):\n x=np.array(list(range(1000)))\n y=x[:,None]@x[None,:]\n return {}',
                       'def on_bar(c,s): return {"target": 2}',
                       'def on_bar(c,s): return {"target": True}',
                       'def on_bar(c,s): return {"target": np.exp(1000)}']:
            with self.subTest(source=source):
                with self.assertRaises((ValueError,FloatingPointError)):code.Program(source).run({}, {})
    def test_code_validation_repeated_normalize_and_invalid_history(self):
        source=code.templates()['templates'][0]['code']
        v=config(strategy_code=source,history_bars=1000)
        self.assertEqual(futures.normalize(v)['history_bars'],1000)
        for history in [31,1001,True,float('nan')]:
            with self.assertRaises(ValueError):code.normalize_code({'strategy_code':source,'history_bars':history})
    def test_same_direction_add_partial_reduce_and_wallet_identity(self):
        data=market((100.,120.,130.));v=config(fee_rate=0,slippage_bps=0)
        ledger=futures.FuturesLedger(v,data,[],RULES)
        def order(amount,side):return Order(stock_id='BTCUSDT',amount=amount,start_time=data.index[0],end_time=data.index[-1],direction=side)
        ledger.begin_bar(data.index[0]);ledger.order(order(1,Order.BUY));ledger.end_bar()
        ledger.begin_bar(data.index[1]);ledger.order(order(1,Order.BUY));ledger.end_bar()
        self.assertEqual(ledger.qty,2);self.assertAlmostEqual(ledger.entry,110);self.assertAlmostEqual(ledger.margin,110)
        ledger.begin_bar(data.index[2]);ledger.order(order(.5,Order.SELL));ledger.end_bar()
        self.assertEqual(ledger.qty,1.5);self.assertAlmostEqual(ledger.margin,82.5);self.assertAlmostEqual(ledger.wallet,v['cash']+10)
        self.assertAlmostEqual(ledger.equity(),v['cash']+40)
    def test_fractional_step_rounding_leaves_no_dust_after_grid_reductions(self):
        data=market();ledger=futures.FuturesLedger(config(fee_rate=0,slippage_bps=0),data,[],{**RULES,'min_notional':0.})
        ledger.begin_bar(data.index[0])
        def order(amount,side):return Order(stock_id='BTCUSDT',amount=amount,start_time=data.index[0],end_time=data.index[-1],direction=side)
        ledger.order(order(.021,Order.BUY))
        ledger.order(order(.021-.010,Order.SELL))
        self.assertEqual(ledger.trades[-1]['quantity'],.011)
        self.assertEqual(ledger.qty,.010)
        ledger.order(order(.009,Order.SELL));ledger.order(order(.001,Order.SELL))
        self.assertEqual(ledger.qty,0);self.assertEqual(ledger.margin,0);self.assertEqual(ledger.entry,0)
        self.assertTrue(all(t['status']=='filled' for t in ledger.trades))
    def test_online_fractional_targets_add_reduce_flip_and_resume_state(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(online,'SESSIONS',Path(temp)/'sessions'):
            job=Path(temp)/'jobgrid';job.mkdir();venue=Venue();venue.clock=32*60000+1
            venue.bars=venue.make_bars(0,[100]*32)
            source='''def on_bar(context, state):
    n=state.get('n',0)
    if context['entry_price'] != (100 if n else 0): return {'target':None}
    target=[0.2,0.6,0.2,-0.2][min(n,3)]
    return {'target':target,'state':{'n':n+1},'reason':'grid'}
'''
            r=online.OnlineRunner({'strategy_code':source,'history_bars':32,'order_notional':200},job,venue);r.bootstrap()
            quantities=[]
            for i in range(4):
                venue.clock+=60000;venue.bars=venue.make_bars((i+1)*60000,[100]*32)
                r.process_bar(venue.bars,venue.clock);quantities.append(venue.qty)
            self.assertTrue(quantities[1]>quantities[0]>0)
            self.assertTrue(0<quantities[2]<quantities[1]);self.assertLess(quantities[3],0)
            self.assertEqual(venue.posts,5);self.assertEqual(r.s['strategy_state']['n'],4)
            self.assertTrue(r.s['orders'][2]['reduce_only']);self.assertTrue(r.s['orders'][3]['reduce_only'])
            resumed=online.OnlineRunner({'resume_id':r.s['id']},job,venue)
            self.assertEqual(resumed.s['strategy_state']['n'],4)
            self.assertEqual(resumed.v['strategy_sha256'],r.v['strategy_sha256'])
            before=venue.posts;resumed.bootstrap();resumed.process_bar(venue.bars,venue.clock)
            self.assertEqual(venue.posts,before)
    def test_online_code_exception_submits_nothing_and_does_not_replay_bar(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(online,'SESSIONS',Path(temp)/'sessions'):
            job=Path(temp)/'joberror';job.mkdir();venue=Venue();venue.clock=32*60000+1;venue.bars=venue.make_bars(0,[100]*32)
            r=online.OnlineRunner({'strategy_code':'def on_bar(c,s): return {"target":1/0}','history_bars':32},job,venue);r.bootstrap()
            venue.clock+=60000;bars=venue.make_bars(60000,[100]*32)
            with self.assertRaises(ZeroDivisionError):r.process_bar(bars,venue.clock)
            r.process_bar(bars,venue.clock);self.assertEqual(venue.posts,0)


if __name__=='__main__':unittest.main()
