from decimal import Decimal
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib import error, parse

import binance_gateway as gateway
import binance_online as online
from binance_demo import DemoTradingClient, DemoError
from binance_signals import ma_cross


class Response:
    def __init__(self,value):self.value=value
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def read(self,*args):return json.dumps(self.value).encode()


class Venue:
    def __init__(self):
        self.item={'key_fingerprint':'unit'};self.qty=Decimal(0);self.orders={};self.posts=0
        self.timeout=False;self.missing=False;self.foreign=False;self.other=False;self.partial=False
        self.clock=240001
        self.permissions={'canTrade':True}
        self.bars=self.make_bars(0,[10,9,8,9])
    def make_bars(self,start,prices):
        return [[start+i*60000,str(p),str(p),str(p),str(p),'1',start+(i+1)*60000-1,'1'] for i,p in enumerate(prices)]
    def get(self,path,params=None,signed=False):
        params=params or {}
        if path.endswith('/time'):return {'serverTime':self.clock}
        if path.endswith('/positionSide/dual'):return {'dualSidePosition':False}
        if path.endswith('/multiAssetsMargin'):return {'multiAssetsMargin':False}
        if path.endswith('/accountConfig'):return dict(self.permissions)
        if path.endswith('/account'):
            return {'totalWalletBalance':'10000','availableBalance':'10000','totalMarginBalance':'10000','totalUnrealizedProfit':'0',
                    'positions':[{'symbol':'ETHUSDT','positionAmt':'1'}] if self.other else []}
        if path.endswith('/positionRisk'):return [{'symbol':'BTCUSDT','positionSide':'BOTH','positionAmt':str(self.qty),'entryPrice':'100','marginType':'isolated'}]
        if path.endswith('/openOrders'):
            return ([{'clientOrderId':'manual','symbol':'BTCUSDT'}] if self.foreign else
                    [r for r in self.orders.values() if r['status'] not in online.TERMINAL])
        if path.endswith('/order'):
            if params['origClientOrderId'] not in self.orders:raise DemoError('not found',-2013)
            return dict(self.orders[params['origClientOrderId']])
        if path.endswith('/exchangeInfo'):return {'symbols':[{'symbol':'BTCUSDT','status':'TRADING','contractType':'PERPETUAL','marginAsset':'USDT',
            'filters':[{'filterType':'MARKET_LOT_SIZE','stepSize':'.001','minQty':'.001','maxQty':'1000'}, {'filterType':'MIN_NOTIONAL','notional':'1'}]}]}
        if path.endswith('/klines'):return self.bars
        if path.endswith('/24hr'):return {'lastPrice':'100'}
        if path.endswith('/income'):return []
        if path.endswith('/userTrades'):
            r=next(x for x in self.orders.values() if x['orderId']==params['orderId'])
            return [{'orderId':r['orderId'],'qty':r['executedQty'],'price':'100','commission':'.01','commissionAsset':'USDT','realizedPnl':'0'}]
        raise AssertionError(path)
    def auth(self,method,path,params):
        if path.endswith('/marginType'):return {'code':200}
        if path.endswith('/leverage'):return {'leverage':params['leverage']}
        if method=='DELETE':
            self.orders[params['origClientOrderId']]['status']='CANCELED';return {}
        self.posts+=1
        if not self.missing:
            qty=Decimal(params['quantity'])
            if self.partial:qty/=2
            self.qty+=qty*(1 if params['side']=='BUY' else -1)
            self.orders[params['newClientOrderId']]={'clientOrderId':params['newClientOrderId'],'symbol':params['symbol'],
                'orderId':self.posts,'status':'PARTIALLY_FILLED' if self.partial else 'FILLED','executedQty':str(qty),'avgPrice':'100'}
        if self.timeout:raise DemoError('timeout',ambiguous=True)
        return {}


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.job=self.root/'jobunit';self.job.mkdir()
        patcher=patch.object(online,'SESSIONS',self.root/'sessions');patcher.start();self.addCleanup(patcher.stop)
        self.venue=Venue()
        self.v={'symbol':'BTCUSDT','short_window':1,'long_window':3,'duration_minutes':1}
    def runner(self):return online.OnlineRunner(self.v,self.job,self.venue)
    def test_position_entry(self):
        runner = self.runner()
        runner.s['positions'] = []
        self.assertEqual(runner.position_entry(Decimal(0)), 0)
        for qty in ('1', '-1'):
            row = {'positionAmt':qty, 'entryPrice':'123.5'}
            runner.s['positions'] = [row]
            self.assertEqual(runner.position_entry(Decimal(qty)), 123.5)
            for bad in (None, 'nan', 'inf', '0', '-1'):
                row['entryPrice'] = bad
                with self.assertRaises(ValueError):
                    runner.position_entry(Decimal(qty))

    def test_live_environment_and_bad_parameters_rejected(self):
        for v in [{'environment':'live'},{'market':'spot'},{'leverage':10},{'poll_seconds':1}, {'order_notional':float('inf')}]:
            with self.assertRaises(ValueError):online.normalize(v)
    def test_order_count_range_and_actionable_errors(self):
        for count in [1,20,100,'100']:
            self.assertEqual(online.normalize({'max_orders':count})['max_orders'],int(count))
        self.assertEqual(online.normalize({})['max_orders'],20)
        for count in [0,-1,101,10000,1.5,True,'',None,'abc',float('inf'),float('nan')]:
            with self.subTest(count=count):
                with self.assertRaisesRegex(ValueError,'委托次数上限.*1～100.*整数'):
                    online.normalize({'max_orders':count})
    def test_start_does_not_backfill_and_new_bar_orders_once(self):
        r=self.runner();r.bootstrap();self.assertEqual(self.venue.posts,0)
        r.process_bar(self.venue.bars,self.venue.clock);self.assertEqual(self.venue.posts,0)
        bars=self.venue.make_bars(60000,[10,9,8,10]);self.venue.clock=300001
        r.process_bar(bars,self.venue.clock)
        self.assertEqual(self.venue.posts,1);self.assertGreater(self.venue.qty,0)
        r.process_bar(bars,self.venue.clock);self.assertEqual(self.venue.posts,1)
    def test_v3_omits_permissions_but_account_config_allows_trading(self):
        r=self.runner();r.bootstrap()
        self.assertIs(r.s['account']['canTrade'],True)
        r.snapshot()
        self.assertIs(r.s['account']['canTrade'],True)
        self.assertEqual(self.venue.posts,0)
    def test_missing_or_denied_permission_never_changes_account_or_submits(self):
        for permissions,message in [({'canTrade':False},'明确报告不可交易'),({},'未返回有效'),({'canTrade':'true'},'未返回有效')]:
            with self.subTest(permissions=permissions):
                self.venue.permissions=permissions
                r=self.runner()
                with patch.object(self.venue,'auth') as write:
                    with self.assertRaisesRegex(ValueError,message):r.bootstrap()
                    write.assert_not_called()
        self.assertEqual(self.venue.posts,0)
    def test_resume_rechecks_permission_instead_of_using_saved_true(self):
        r=self.runner();r.bootstrap();self.venue.permissions={'canTrade':False}
        resumed=online.OnlineRunner({'resume_id':r.s['id']},self.job,self.venue)
        with patch.object(self.venue,'auth') as write:
            with self.assertRaisesRegex(ValueError,'明确报告不可交易'):resumed.bootstrap()
            write.assert_not_called()
    def test_timeout_after_fill_queries_original_id_never_reposts(self):
        r=self.runner();r.bootstrap();self.venue.timeout=True
        r.submit('BUY',Decimal('1'),300000,'open')
        r.submit('BUY',Decimal('1'),300000,'open')
        self.assertEqual(self.venue.posts,1);self.assertEqual(r.s['expected_qty'],'1')
        self.assertEqual(r.s['orders'][0]['status'],'FILLED')
    def test_unknown_order_survives_restart_without_resend(self):
        r=self.runner();r.bootstrap();self.venue.timeout=True;self.venue.missing=True
        with self.assertRaisesRegex(ValueError,'不会重新发送'):r.submit('BUY',Decimal('1'),300000,'open')
        self.assertEqual(r.s['orders'][0]['status'],'UNKNOWN')
        restored=online.OnlineRunner({'resume_id':r.s['id']},self.job,self.venue)
        with self.assertRaises(ValueError):restored.submit('BUY',Decimal('1'),300000,'open')
        self.assertEqual(self.venue.posts,1)
        with self.assertRaisesRegex(ValueError,'不能新建任务'):online.normalize(self.v)
    def test_partial_fill_can_be_cancelled_without_reopening(self):
        r=self.runner();r.bootstrap();self.venue.partial=True
        with self.assertRaisesRegex(ValueError,'仍在执行'):r.submit('BUY',Decimal('1'),300000,'open')
        self.venue.partial=False;r.finish('test stop')
        self.assertEqual(self.venue.qty,0);self.assertEqual(r.s['phase'],'stopped')
        self.assertEqual(self.venue.posts,2)
    def test_manual_position_or_order_is_never_adopted(self):
        for mode in ['qty','foreign','other']:
            r=self.runner();self.venue.qty=Decimal('1') if mode=='qty' else Decimal(0)
            self.venue.foreign=mode=='foreign';self.venue.other=mode=='other'
            with self.assertRaises(ValueError):r.bootstrap()
        self.assertEqual(self.venue.posts,0)
    def test_stale_and_disconnected_signals_are_skipped(self):
        r=self.runner();r.bootstrap()
        r.process_bar(self.venue.make_bars(60000,[10,9,8,10]),400000)
        self.assertEqual(self.venue.posts,0)
        r.process_bar(self.venue.make_bars(240000,[10,9,8,10]),480001)
        self.assertEqual(self.venue.posts,0)
    def test_stop_closes_only_owned_position_or_keeps_by_choice(self):
        r=self.runner();r.bootstrap();r.submit('BUY',Decimal('1'),300000,'open');r.finish('stop')
        self.assertEqual(self.venue.qty,0)
        job2=self.root/'jobtwo';job2.mkdir();v={**self.v,'stop_action':'keep'}
        r=online.OnlineRunner(v,job2,self.venue);r.bootstrap();r.submit('SELL',Decimal('1'),300000,'open');r.finish('stop')
        self.assertEqual(self.venue.qty,-1);self.assertEqual(r.s['phase'],'stopped')
    def test_stop_request_prevents_new_post(self):
        r=self.runner();r.bootstrap();(self.job/'stop.json').write_text('{}')
        r.submit('BUY',Decimal('1'),300000,'open')
        self.assertEqual(self.venue.posts,0);self.assertEqual(r.s['orders'][0]['status'],'REJECTED')
    def test_too_small_budget_is_not_increased(self):
        r=self.runner();r.bootstrap();r.rules['min_notional']='500'
        r.process_bar(self.venue.make_bars(60000,[10,9,8,10]),300001)
        self.assertEqual(self.venue.posts,0)
    def test_shared_signal_contract(self):
        self.assertEqual(ma_cross([10,9,8,10],1,3),1)
        self.assertEqual(ma_cross([8,9,10,8],1,3),-1)

    def test_complete_online_loop_signal_order_receipts_and_cooperative_stop(self):
        self.v['duration_minutes']=15
        r=self.runner()
        def tick(_):
            if self.venue.posts:
                (self.job/'stop.json').write_text('{}')
            else:
                self.venue.bars=self.venue.make_bars(60000,[10,9,8,10]);self.venue.clock=300001
        with patch.object(online.time,'sleep',side_effect=tick):result=r.run()
        self.assertEqual(result['phase'],'stopped');self.assertEqual(self.venue.posts,2)
        self.assertEqual(self.venue.qty,0)
        self.assertTrue(all(o['status']=='FILLED' for o in r.s['orders']))
        self.assertTrue(all(o['fills_complete'] for o in r.s['orders']))


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        p=patch.object(gateway,'STORE',Path(self.temp.name)/'keys.json');p.start();self.addCleanup(p.stop)
        self.value={'environment':'demo','market':'usdm','api_key':'unitKeyForOnline','api_secret':'unitSecretForOnline'}
    def test_legacy_or_real_keys_cannot_start_demo(self):
        gateway.save(self.value)
        with self.assertRaisesRegex(ValueError,'专用密钥'):DemoTradingClient()
        with self.assertRaisesRegex(ValueError,'不匹配'):gateway.save({**self.value,'key_origin':'live'})
    def client(self):
        gateway.save({**self.value,'key_origin':'demo'})
        return DemoTradingClient()
    def test_host_lock_allowlist_and_key_removal(self):
        c=self.client();c.base='https://fapi.binance.com'
        with patch.object(c.opener,'open') as opened:
            with self.assertRaises(ValueError):c.auth('POST','/fapi/v1/order',{})
            opened.assert_not_called()
        c=self.client()
        with patch.object(c.opener,'open') as opened:
            with self.assertRaises(ValueError):c.auth('POST','/sapi/v1/capital/withdraw/apply',{})
            opened.assert_not_called()
        gateway.clear({'environment':'demo','market':'usdm'})
        with self.assertRaisesRegex(ValueError,'更改或移除'):c.get('/fapi/v1/time')
    def test_order_signed_body_and_unknown_errors_redacted(self):
        c=self.client();requests=[]
        def send(req,timeout):
            requests.append(req)
            if req.get_method()=='GET':return Response({'serverTime':12345})
            raise error.HTTPError('https://host/?secret=unitSecretForOnline',503,'unitSecretForOnline',{},io.BytesIO(b'bad'))
        with patch.object(c.opener,'open',side_effect=send):
            with self.assertRaises(DemoError) as caught:
                c.auth('POST','/fapi/v1/order',{'symbol':'BTCUSDT','side':'BUY','type':'MARKET','quantity':'1','newClientOrderId':'qonunit'})
        self.assertTrue(caught.exception.ambiguous);self.assertNotIn('unitSecretForOnline',str(caught.exception))
        self.assertEqual(len(requests),2)
        posted=requests[-1];self.assertEqual(posted.full_url,'https://demo-fapi.binance.com/fapi/v1/order')
        body=parse.parse_qs(posted.data.decode());self.assertEqual(body['timestamp'],['12345']);self.assertIn('signature',body)


if __name__=='__main__':unittest.main()
