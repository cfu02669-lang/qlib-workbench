import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from qlib.backtest.decision import Order

import binance_futures_backtest as f
from binance_history import normalize, paged, candles, funding_events


def config(**kw):
    return normalize(dict(start='2026-10-01T00:00',end='2026-10-02T00:00',**kw))


def market(prices=(100.,100.), lows=None):
    idx=pd.date_range('2026-10-01',periods=len(prices),freq='h')
    data=pd.DataFrame({k:prices for k in ['open','high','low','close','mark_open','mark_high','mark_low','mark_close']},index=idx)
    data['volume']=100.; data['amount']=10000.
    if lows is not None:data['mark_low']=lows
    return data


RULES={'step_size':.001,'min_qty':.001,'max_qty':100000.,'min_notional':5.}


class FuturesTests(unittest.TestCase):
    def order(self, amount=1, side=Order.BUY):
        return Order(stock_id='BTCUSDT',amount=amount,start_time=pd.Timestamp('2026-10-01'),end_time=pd.Timestamp('2026-10-01T00:59:59'),direction=side)

    def test_linear_pnl_margin_and_fee_not_spot_cash(self):
        v=config(leverage=2,fee_rate=.001,slippage_bps=0)
        data=market((100.,120.)); l=f.FuturesLedger(v,data,[],RULES)
        l.begin_bar(data.index[0]);l.order(self.order());l.end_bar()
        self.assertAlmostEqual(l.margin,50);self.assertAlmostEqual(l.wallet,v['cash']-.1)
        l.begin_bar(data.index[1]);l.order(self.order(side=Order.SELL));l.end_bar()
        self.assertAlmostEqual(l.wallet,v['cash']+20-.1-.12);self.assertEqual(l.qty,0)

    def test_positive_funding_long_pays_short_receives(self):
        data=market();t=int(data.index[1].timestamp()*1000)
        for side,expected in [(Order.BUY,-1.),(Order.SELL,1.)]:
            l=f.FuturesLedger(config(fee_rate=0,slippage_bps=0),data,[{'time':t,'rate':.01,'mark_price':100.}],RULES)
            l.begin_bar(data.index[0]);l.order(self.order(side=side));l.end_bar()
            l.begin_bar(data.index[1]);l.end_bar()
            self.assertAlmostEqual(l.funding_pnl,expected)
            self.assertAlmostEqual(l.wallet,l.v['cash']+expected)

    def test_funding_at_open_precedes_new_position(self):
        data=market();t=int(data.index[0].timestamp()*1000)
        l=f.FuturesLedger(config(fee_rate=0,slippage_bps=0),data,[{'time':t,'rate':.01,'mark_price':100.}],RULES)
        l.begin_bar(data.index[0]);l.order(self.order());l.end_bar()
        self.assertEqual(l.funding_pnl,0.)

    def test_intrabar_mark_liquidation_and_gap_insurance_are_explicit(self):
        data=market((100.,100.),lows=(100.,80.))
        v=config(leverage=10,fee_rate=0,slippage_bps=0)
        l=f.FuturesLedger(v,data,[],RULES)
        l.begin_bar(data.index[0]);l.order(self.order());l.end_bar()
        l.begin_bar(data.index[1]);l.end_bar()
        self.assertTrue(l.liquidated);self.assertEqual(l.qty,0)
        self.assertGreaterEqual(l.wallet,v['cash']-10-1e-8)
        data=market((100.,50.));l=f.FuturesLedger(v,data,[],RULES)
        l.begin_bar(data.index[0]);l.order(self.order());l.end_bar()
        l.begin_bar(data.index[1]);l.end_bar()
        self.assertAlmostEqual(l.wallet,v['cash']-10);self.assertGreater(l.insurance,0)

    def test_no_reopen_after_liquidation_and_margin_rejection(self):
        data=market();l=f.FuturesLedger(config(),data,[],RULES)
        l.begin_bar(data.index[0]);l.order(self.order(10000))
        self.assertEqual(l.trades[-1]['status'],'rejected');self.assertEqual(l.qty,0)
        l.liquidated=True;l.order(self.order());self.assertEqual(l.qty,0)

    def test_validation_rejects_harmful_or_unsupported_requests(self):
        for values in [{'market':'spot'},{'leverage':float('nan')},{'leverage':True},{'short_window':float('inf')},{'short_window':20},
                       {'interval':'1d'},{'symbol':'../SECRET'},{'maintenance_rate':.2,'leverage':20}]:
            with self.assertRaises(ValueError):config(**values)

    def test_pagination_continuity_and_corrupt_candles_fail_closed(self):
        from unittest.mock import Mock
        client=Mock();client.get.side_effect=[[[0],[10]],[[20]]]
        rows=paged(client,'/fapi/v1/klines',{},0,20,0,10,lambda *a:None)
        self.assertEqual(rows,[[0],[10],[20]])
        self.assertEqual(client.get.call_args_list[1].args[1]['startTime'],20)
        client.get.side_effect=[[[10],[0]]]
        with self.assertRaisesRegex(ValueError,'时间顺序'):paged(client,'/x',{},0,20,0,10,lambda *a:None)
        with self.assertRaises(ValueError):candles([[0,1,1,2,1,0,9,0]],10)

    def test_funding_clock_offsets_preserved_and_intrabar_rejected(self):
        raw={'fundingTime':3600003,'fundingRate':'0.001','markPrice':'100'}
        parsed=funding_events([raw],3600000)
        self.assertEqual(parsed[0]['time'],3600000)
        self.assertEqual(parsed[0]['source_time'],3600003)
        self.assertEqual(parsed[0]['offset_ms'],3)
        with self.assertRaisesRegex(ValueError,'中途'):funding_events([{**raw,'fundingTime':3601001}],3600000)
        with self.assertRaisesRegex(ValueError,'重复'):funding_events([raw,raw],3600000)

    def test_native_qlib_scheduler_executor_and_causal_signals(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);provider=root/'provider';(provider/'calendars').mkdir(parents=True)
            (provider/'instruments').mkdir()
            idx=pd.date_range('2026-09-20T00:00',periods=350,freq='h')
            close=100+np.sin(np.arange(len(idx))*.7)*5
            data=pd.DataFrame({k:close for k in ['open','close','mark_open','mark_close']},index=idx)
            data['high']=data.open+1;data['low']=data.open-1
            data['mark_high']=data.open+1;data['mark_low']=data.open-1
            data['volume']=100.;data['amount']=data.volume*data.close
            data.index.name='datetime';data.to_parquet(provider/'quotes.parquet')
            event = dict(fundingTime=config()['start_ms'],fundingRate=0,markPrice=100)
            (provider/'funding.json').write_text(json.dumps(funding_events([event],3600000)))
            (provider/'calendars/60min.txt').write_text('\n'.join(idx.strftime('%Y-%m-%d %H:%M:%S'))+'\n')
            (provider/'instruments/all.txt').write_text(f'BTCUSDT\t{idx[0]}\t{idx[-1]}\n')
            item = dict(symbol='BTCUSDT', contractType='PERPETUAL', marginAsset='USDT', filters=[
                dict(filterType='LOT_SIZE',stepSize='.001',minQty='.001',maxQty='100000'),
                dict(filterType='MIN_NOTIONAL',notional='5')])
            (provider/'exchange_rules.json').write_text(json.dumps(item))
            source={'status':'ready','environment':'live','market':'usdm','funding_events':1,'symbol':'BTCUSDT','freq':'60min','rules':RULES,'sha256':{n:hashlib.sha256((provider/n).read_bytes()).hexdigest()
                for n in ['exchange_rules.json','quotes.parquet','funding.json','calendars/60min.txt','instruments/all.txt']}}
            (provider/'source.json').write_text(json.dumps(source))
            for name in ['binance_history.py','binance_futures_backtest.py','binance_signals.py']:
                (root/name).write_bytes((f.ROOT/name).read_bytes())
            job=root/'jobtest';job.mkdir()
            with patch.object(f,'ROOT',root):
                result=f.execute(config(short_window=2,long_window=5),job,snapshot=provider)
            s=result['summary'];self.assertEqual(s['bars'],25)
            self.assertGreater(s['filled_orders'],0);self.assertIn('SimulatorExecutor',s['engine'])
            signals=pd.read_csv(root/'results/binance_usdm/jobtest/signals.csv')
            self.assertTrue((pd.to_datetime(signals.signal_time)<pd.to_datetime(signals.time)).all())
            report=pd.read_csv(root/'results/binance_usdm/jobtest/report.csv')
            self.assertTrue(np.allclose(report.equity,report.wallet+report.unrealized_pnl))
            self.assertAlmostEqual(report.equity.iloc[-1],s['final_equity'])
            from binance_strategy import templates
            ai_code=templates()['templates'][0]['code']
            codejob=root/'jobcode';codejob.mkdir()
            with patch.object(f,'ROOT',root):
                ai_result=f.execute(config(strategy_code=ai_code,history_bars=128),codejob,snapshot=provider)
            with patch.object(f,'ROOT',root):
                for name in source['sha256']:
                    path = provider/name
                    original = path.read_bytes()
                    path.write_bytes(original + b'x')
                    with self.assertRaisesRegex(ValueError, '快照已变化'):
                        f.execute(config(strategy_code=ai_code,history_bars=128),codejob,snapshot=provider)
                    path.write_bytes(original)
                with self.assertRaisesRegex(ValueError, '不匹配'):
                    f.verified_snapshot(provider, {'environment':'demo'})
            codeout=root/'results/binance_usdm/jobcode'
            self.assertEqual(ai_result['summary']['bars'],25)
            self.assertEqual((codeout/'strategy.py').read_text(encoding='utf-8'),ai_code)
            self.assertEqual(ai_result['summary']['implementation_sha256']['strategy.py'],hashlib.sha256(ai_code.encode('utf-8')).hexdigest())
            code_signals=pd.read_csv(codeout/'signals.csv')
            self.assertEqual(len(code_signals),25)
            self.assertTrue((pd.to_datetime(code_signals.signal_time)<pd.to_datetime(code_signals.time)).all())
            self.assertTrue(all(json.loads(m)['train_samples']>=64 for m in code_signals.metrics))


if __name__=='__main__':unittest.main()
