"""Closed-bar strategy -> Demo orders -> venue receipts -> durable reconciliation.

Only demo USD-M, single symbol, one-way isolated positions. Never re-POST an
ambiguous order. An existing nonzero/manual position is never silently adopted.
"""
from decimal import Decimal, ROUND_DOWN
import datetime as dt
import hashlib
import json
import math
from pathlib import Path
import time

from filelock import FileLock

import binance_gateway as gateway
from binance_demo import DemoTradingClient, DemoError
from binance_signals import ma_cross
from storage import atomic_json
from binance_strategy import normalize_code, CodeStrategy, context as strategy_context

ROOT=Path(__file__).resolve().parent
SESSIONS=ROOT/'data/binance_online'
INTERVALS={'1m':60000,'5m':300000,'15m':900000,'1h':3600000}
TERMINAL={'FILLED','CANCELED','REJECTED','EXPIRED','EXPIRED_IN_MATCH'}


def ready():
    c=gateway.config({'environment':'demo','market':'usdm'})
    return c.get('demo_trading_ready',False)


def load_session(ident):
    if not isinstance(ident,str) or not ident.isalnum():raise ValueError('无效在线会话ID')
    return json.loads((SESSIONS/ident/'state.json').read_text(encoding='utf-8'))


def require_no_other_unknown(exclude=None):
    for p in SESSIONS.glob('*/state.json'):
        if p.parent.name==exclude:continue
        try:s=json.loads(p.read_text(encoding='utf-8'))
        except Exception:raise ValueError('历史在线会话损坏，请先核对订单记录') from None
        if any(o.get('status') not in TERMINAL for o in s.get('orders',[])):
            raise ValueError('其他会话有未确认订单，请先恢复该会话对账，不能新建任务绕过未知委托')


def normalize(value):
    value=dict(value)
    if 'strategy_code' in value:value.update(short_window=5,long_window=20,direction='both')
    if value.get('environment','demo')!='demo' or value.get('market','usdm')!='usdm':
        raise ValueError('在线执行仅支持模拟盘U本位，不能切换为实盘')
    if value.get('resume_id'):
        previous=load_session(value['resume_id'])
        if previous['phase']=='stopped':raise ValueError('已正常停止的会话请新建运行')
        return {**previous['settings'],'resume_id':previous['id'],'resume_stop':value.get('resume_stop') is True}
    require_no_other_unknown()
    symbol=str(value.get('symbol','BTCUSDT')).strip().upper()
    if not symbol.isalnum() or not symbol.endswith('USDT') or len(symbol)>30:raise ValueError('请输入USDT永续合约代码')
    interval=value.get('interval','1m')
    if interval not in INTERVALS:raise ValueError('周期支持1m/5m/15m/1h')
    out={'environment':'demo','market':'usdm','symbol':symbol,'interval':interval}
    code_settings=normalize_code(value)
    for name,default,low,high in [('short_window',5,1,299),('long_window',20,2,300),('leverage',2,1,5),
            ('poll_seconds',5,5,60),('duration_minutes',120,1,1440),('max_orders',20,1,100)]:
        label='委托次数上限（max_orders）' if name=='max_orders' else name
        try:x=float(value.get(name,default))
        except Exception:raise ValueError(label+f'须为{low}～{high}的整数') from None
        if isinstance(value.get(name),bool) or not math.isfinite(x) or x!=int(x) or not low<=x<=high:raise ValueError(label+f'须为{low}～{high}的整数')
        out[name]=int(x)
    if out['short_window']>=out['long_window']:raise ValueError('短均线必须小于长均线')
    if code_settings:
        out.update(code_settings);out['long_window']=out['history_bars']-1
    try:budget=float(value.get('order_notional',200))
    except Exception:raise ValueError('委托预算无效') from None
    if not math.isfinite(budget) or not 10<=budget<=5000:raise ValueError('模拟委托预算须为10至5000 USDT')
    out['order_notional']=budget
    out['direction']=value.get('direction','both')
    out['stop_action']=value.get('stop_action','close')
    if out['direction'] not in ('both','long') or out['stop_action'] not in ('close','keep'):raise ValueError('方向或停止处理方式无效')
    return out


def client_id(session,bar,leg):
    return 'qon'+hashlib.sha256(f'{session}:{bar}:{leg}'.encode()).hexdigest()[:28]


class OnlineRunner:
    def __init__(self,settings,job,client=None):
        self.v=normalize(settings);self.job=Path(job);self.client=client or DemoTradingClient()
        if self.v.get('resume_id'):
            self.s=load_session(self.v['resume_id'])
            if self.s.get('key_fingerprint')!=self.client.item.get('key_fingerprint'):
                raise ValueError('模拟密钥已变更，不能自动恢复原会话；请先人工核对原仓位与订单')
        else:
            self.s={'id':self.job.name,'settings':self.v,'phase':'preparing','expected_qty':'0',
                    'key_fingerprint':self.client.item.get('key_fingerprint'),'orders':[], 'events':[],
                    'samples':[],'funding':[],'watermark':None,'created_ms':None,'last_signal':None}
        self.s['job_id']=self.job.name
        self.folder=SESSIONS/self.s['id'];self.folder.mkdir(parents=True,exist_ok=True)
        self.rules=None;self.last_income=0
        self.code=CodeStrategy(self.v,self.folder) if self.v.get('strategy_code') else None
        self.s.setdefault('strategy_state',{})

    def save(self):
        self.s['updated_at']=dt.datetime.now(dt.timezone.utc).isoformat()
        atomic_json(self.folder/'state.json',self.s)

    def event(self,message):
        self.s['events'].append({'time':dt.datetime.now(dt.timezone.utc).isoformat(),'message':message})
        self.s['events']=self.s['events'][-500:];self.save()
        print(message,flush=True)

    def progress(self,title,detail=''):
        atomic_json(self.job/'progress.json',{'stage':'online','title':title,'detail':detail,
                    'updated_at':dt.datetime.now(dt.timezone.utc).isoformat()})

    def now(self):return int(self.client.get('/fapi/v1/time')['serverTime'])

    def reconcile_orders(self,allow_pending=False):
        for record in self.s['orders']:
            if record['status'] in TERMINAL:continue
            try:r=self.client.get('/fapi/v1/order',{'symbol':self.v['symbol'],'origClientOrderId':record['client_id']},signed=True)
            except DemoError as exc:
                if exc.code==-2013:
                    raise ValueError('尚未查到已登记的订单，状态未知；已停止自动执行，不会重新发送') from None
                raise
            if r.get('clientOrderId')!=record['client_id'] or r.get('symbol')!=self.v['symbol']:
                raise ValueError('订单回报身份不匹配')
            qty=Decimal(str(r.get('executedQty','0')));applied=Decimal(record.get('applied_qty','0'))
            if qty<applied:raise ValueError('订单累计成交数量倒退，停止自动执行')
            expected=Decimal(self.s['expected_qty'])+(qty-applied)*(1 if record['side']=='BUY' else -1)
            record.update(status=r['status'],applied_qty=str(qty),order_id=r.get('orderId'),
                          executed_qty=str(qty),avg_price=r.get('avgPrice'),cum_quote=r.get('cumQuote'))
            self.s['expected_qty']=str(expected);self.save()
            if record['status'] not in TERMINAL and not allow_pending:
                raise ValueError('订单仍在执行，已停止后续委托；请稍后恢复并对账')

    def snapshot(self,allow_pending=False):
        self.reconcile_orders(allow_pending)
        account=self.client.get('/fapi/v3/account',signed=True)
        if any(p.get('symbol')!=self.v['symbol'] and Decimal(str(p.get('positionAmt',0))) for p in account.get('positions',[])):
            raise ValueError('检测到其他合约仓位，本会话要求独立模拟账户；停止自动执行')
        positions=self.client.get('/fapi/v3/positionRisk',{'symbol':self.v['symbol']},signed=True)
        rows=[p for p in positions if p.get('symbol')==self.v['symbol']]
        if any(p.get('positionSide','BOTH')!='BOTH' and Decimal(str(p.get('positionAmt',0))) for p in rows):
            raise ValueError('检测到双向仓位，在线首版只支持单向持仓')
        qty=sum((Decimal(str(p.get('positionAmt',0))) for p in rows),Decimal(0))
        if qty and any(str(p.get('marginType','isolated')).lower()!='isolated' for p in rows if Decimal(str(p.get('positionAmt',0)))):
            raise ValueError('持仓保证金模式不是逐仓，停止自动执行')
        expected=Decimal(self.s['expected_qty'])
        if abs(qty-expected)>Decimal('0.00000001'):
            raise ValueError('币安仓位与本任务成交账本不符，可能有人工操作或强平；已停止，未接管或平掉未知仓位')
        opened=self.client.get('/fapi/v1/openOrders',{'symbol':self.v['symbol']},signed=True)
        own={o['client_id'] for o in self.s['orders']}
        if any(o.get('clientOrderId') not in own for o in opened):
            raise ValueError('该合约存在非本任务挂单，请人工处理后再运行')
        self.s['account']={k:account.get(k) for k in ('totalWalletBalance','availableBalance','totalMarginBalance','totalUnrealizedProfit')}
        # V3 account reports balances, not trading permissions.
        self.s['account']['canTrade']=self.s.get('account_config',{}).get('canTrade')
        self.s['positions']=[{k:p.get(k) for k in ('symbol','positionAmt','positionSide','entryPrice','markPrice','unRealizedProfit','liquidationPrice','marginType')} for p in rows]
        self.s['open_orders']=[{k:o.get(k) for k in ('clientOrderId','orderId','status','executedQty','origQty','side')} for o in opened]
        self.save()
        return account,qty,opened

    def bootstrap(self):
        self.progress('在线模拟盘准备','核对密钥、单向仓位、逐仓与订单规则')
        require_no_other_unknown(self.s['id'])
        mode=self.client.get('/fapi/v1/positionSide/dual',signed=True)
        if mode.get('dualSidePosition') is not False:raise ValueError('请先在模拟盘设置单向持仓模式，程序不会更改全账户持仓模式')
        multi=self.client.get('/fapi/v1/multiAssetsMargin',signed=True)
        if multi.get('multiAssetsMargin') is not False:raise ValueError('在线首版要求模拟盘单资产保证金模式')
        permissions=self.client.get('/fapi/v1/accountConfig',signed=True)
        self.s['account_config']={'canTrade':permissions.get('canTrade'),'source':'/fapi/v1/accountConfig'}
        self.save()
        if permissions.get('canTrade') is False:raise ValueError('模拟盘账户配置明确报告不可交易，请核对账户状态')
        if permissions.get('canTrade') is not True:raise ValueError('模拟盘账户配置接口未返回有效的交易权限字段，尚不能确认权限')
        account,qty,opened=self.snapshot(allow_pending=bool(self.v.get('resume_id')))
        info=self.client.get('/fapi/v1/exchangeInfo')
        symbol=next((x for x in info.get('symbols',[]) if x.get('symbol')==self.v['symbol']),None)
        if not symbol or symbol.get('status')!='TRADING' or symbol.get('contractType')!='PERPETUAL' or symbol.get('marginAsset')!='USDT':
            raise ValueError('模拟盘没有可交易的该USDT永续合约')
        filters={x['filterType']:x for x in symbol['filters']}
        lot=filters.get('MARKET_LOT_SIZE') or filters['LOT_SIZE']
        self.rules={'step':lot['stepSize'],'min_qty':lot['minQty'],'max_qty':lot['maxQty'],
                    'min_notional':filters.get('MIN_NOTIONAL',{}).get('notional','0')}
        if Decimal(self.rules['step'])<=0:raise ValueError('数量规则无效')
        if self.s['created_ms'] is None:
            if qty or opened:raise ValueError('新任务要求该合约没有持仓或挂单')
            try:self.client.auth('POST','/fapi/v1/marginType',{'symbol':self.v['symbol'],'marginType':'ISOLATED'})
            except DemoError as exc:
                if exc.code!=-4046:raise
            reply=self.client.auth('POST','/fapi/v1/leverage',{'symbol':self.v['symbol'],'leverage':self.v['leverage']})
            if int(reply.get('leverage',0))!=self.v['leverage']:raise ValueError('模拟杠杆设置未确认')
            self.s['created_ms']=self.now()
            bars,now=self.closed_bars()
            self.s['watermark']=int(bars[-1][6])
            self.s['initial_account']=dict(self.s['account'])
            self.event('准备完成；从下一根完整K线开始，不回补历史订单')
        else:
            # Resume reads original receipts and positions, never resubmits old orders.
            self.event('已恢复订单与仓位对账，不重新发送已登记委托')
        self.s.pop('error',None);self.s['phase']='running';self.save()

    def closed_bars(self):
        now=self.now()
        bars=self.client.get('/fapi/v1/klines',{'symbol':self.v['symbol'],'interval':self.v['interval'],'limit':min(1500,self.v['long_window']+3)})
        bars=[b for b in bars if int(b[6])<now]
        need=self.v['long_window']+1;bars=bars[-need:];step=INTERVALS[self.v['interval']]
        if len(bars)<need or any(int(bars[i+1][0])-int(bars[i][0])!=step for i in range(len(bars)-1)):
            raise ValueError('已完成行情不足或不连续，停止发出信号')
        ma_cross([b[4] for b in bars],self.v['short_window'],self.v['long_window'])
        return bars,now

    def submit(self,side,quantity,bar,leg,reduce_only=False):
        cid=client_id(self.s['id'],bar,leg)
        if any(o['client_id']==cid for o in self.s['orders']):
            self.reconcile_orders();return
        if not reduce_only and len(self.s['orders'])>=self.v['max_orders']:raise ValueError('已达订单次数上限')
        # Qlib order object is the intent boundary; actual receipts come from Demo.
        from qlib.backtest.decision import Order
        from pandas import Timestamp, Timedelta
        intent_time=Timestamp(self.now(),unit='ms')
        intent=Order(stock_id=self.v['symbol'],amount=float(quantity),start_time=intent_time,
                     end_time=intent_time+Timedelta(seconds=self.v['poll_seconds']),
                     direction=Order.BUY if side=='BUY' else Order.SELL)
        record={'client_id':cid,'symbol':intent.stock_id,'side':side,'quantity':str(quantity),
                'reduce_only':reduce_only,'bar_close':bar,'leg':leg,'status':'INTENT','applied_qty':'0'}
        self.s['orders'].append(record);self.save()  # Durable intent before any POST.
        if not reduce_only and (self.job/'stop.json').exists():
            record['status']='REJECTED';record['error']='已请求停止，未发送开仓订单';self.save();return
        payload={'symbol':self.v['symbol'],'side':side,'type':'MARKET','quantity':str(quantity),
                 'newClientOrderId':cid,'newOrderRespType':'RESULT'}
        if reduce_only:payload['reduceOnly']='true'
        try:self.client.auth('POST','/fapi/v1/order',payload)
        except DemoError as exc:
            if not exc.ambiguous:
                record['status']='REJECTED';record['error']=str(exc);self.save();raise
            record['status']='UNKNOWN';record['error']=str(exc);self.save()
        except Exception:
            record['status']='UNKNOWN';self.save()
            raise ValueError('委托响应未知，保留原订单编号，停止后续委托') from None
        self.reconcile_orders()  # Always query by stable client ID, never repeat POST.
        self.snapshot()

    def process_bar(self,bars,now):
        bar=int(bars[-1][6]);previous=self.s['watermark'];step=INTERVALS[self.v['interval']]
        if bar<=previous:return
        self.s['watermark']=bar
        if self.code:
            self.save()  # Never replay this completed bar, including after code failure.
            if bar-previous!=step or now-bar>self.v['poll_seconds']*2000+5000:
                self.event('行情中断或信号已过期，跳过该根K线，不追发历史订单');return
            self.process_code_bar(bars,now);return
        cross=ma_cross([b[4] for b in bars],self.v['short_window'],self.v['long_window'])
        self.s['last_signal']={'bar_close':bar,'cross':cross,'observed_at':now}
        self.save()  # A crash can skip a signal, but cannot replay an old one.
        if bar-previous!=step or now-bar>self.v['poll_seconds']*2000+5000:
            self.event('行情中断或信号已过期，跳过该根K线，不追发历史订单');return
        if not cross:return
        account,qty,_=self.snapshot()
        if qty:
            self.submit('SELL' if qty>0 else 'BUY',abs(qty),bar,'close',True)
        if cross<0 and self.v['direction']=='long':return
        if (self.job/'stop.json').exists() or len(self.s['orders'])>=self.v['max_orders']:
            self.event('已请求停止或达到次数上限，跳过新开仓');return
        account,qty,_=self.snapshot()
        if qty:raise ValueError('平仓尚未确认，停止反向开仓')
        ticker=self.client.get('/fapi/v1/ticker/24hr',{'symbol':self.v['symbol']})
        price=Decimal(str(ticker['lastPrice']))
        free=Decimal(str(account.get('availableBalance','0')))
        budget=min(Decimal(str(self.v['order_notional'])),free*Decimal('.25')*self.v['leverage'])
        step_size=Decimal(self.rules['step'])
        qty=(budget/(price*Decimal('1.01'))/step_size).to_integral_value(rounding=ROUND_DOWN)*step_size
        if qty<Decimal(self.rules['min_qty']) or qty>Decimal(self.rules['max_qty']) or qty*price<Decimal(self.rules['min_notional']):
            self.event('当前预算或可用余额不满足最小订单规则，跳过开仓，不自动增加预算');return
        self.submit('BUY' if cross>0 else 'SELL',qty,bar,'open')

    def position_entry(self, qty):
        import math
        active = [p for p in self.s['positions'] if Decimal(str(p['positionAmt']))]
        if not active and qty == 0:
            return 0.0
        if len(active) != 1 or Decimal(str(active[0]['positionAmt'])) != qty:
            raise ValueError('持仓数量与成本价记录不一致')
        price = float(active[0].get('entryPrice') or 0)
        if not math.isfinite(price) or price <= 0:
            raise ValueError('持仓成本价缺失或无效，停止策略执行')
        return price

    def process_code_bar(self,bars,now):
        account,qty,unused=self.snapshot()
        equity=Decimal(str(account.get('totalMarginBalance','0')))
        budget=min(Decimal(str(self.v['order_notional'])),max(Decimal(0),equity)*Decimal('.25')*self.v['leverage'])
        ctx=strategy_context(bars,self.v,equity=float(equity),wallet=float(account.get('totalWalletBalance','0')),
                             position_qty=float(qty),entry_price=self.position_entry(qty),max_notional=float(budget),fee_rate=.0005,slippage_bps=2.)
        result=self.code.decide(ctx,self.s['strategy_state'])
        self.s['strategy_state']=result['state'];target=result['target'];bar=int(bars[-1][6])
        self.s['last_signal']={'bar_close':bar,'target':target,'reason':result['reason'],'metrics':result['metrics'],'observed_at':now}
        self.save()  # State and intent are durable before venue submission.
        if target is None:return
        ticker=self.client.get('/fapi/v1/ticker/24hr',{'symbol':self.v['symbol']})
        price=Decimal(str(ticker['lastPrice']));step=Decimal(self.rules['step'])
        if not price.is_finite() or price<=0:raise ValueError('下单前价格无效')
        desired=(budget*Decimal(str(abs(target)))/(price*Decimal('1.01'))/step).to_integral_value(rounding=ROUND_DOWN)*step
        if target<0:desired=-desired
        if qty*desired<0:
            self.submit('SELL' if qty>0 else 'BUY',abs(qty),bar,'code-close',True)
            account,qty,unused=self.snapshot()
            if qty:raise ValueError('平仓尚未确认，停止反向开仓')
        delta=desired-qty
        reducing=bool(qty and delta*qty<0)
        if not delta:return
        if not reducing and ((self.job/'stop.json').exists() or len(self.s['orders'])>=self.v['max_orders']):return
        amount=abs(delta)
        if amount<Decimal(self.rules['min_qty']) or amount>Decimal(self.rules['max_qty']) or (not reducing and amount*price<Decimal(self.rules['min_notional'])):
            self.event('网格调仓量不满足最小订单规则，跳过，不增加预算');return
        if not reducing and amount*price/Decimal(str(self.v['leverage']))*Decimal('1.02')>Decimal(str(account.get('availableBalance','0'))):
            self.event('网格加仓可用保证金不足，跳过');return
        self.submit('BUY' if delta>0 else 'SELL',amount,bar,'code-reduce' if reducing else 'code-open',reducing)

    def collect_receipts(self,now):
        if now-self.last_income<60000:return
        self.last_income=now
        self.s['funding']=self.client.get('/fapi/v1/income',{'symbol':self.v['symbol'],'incomeType':'FUNDING_FEE',
                                      'startTime':self.s['created_ms'],'limit':1000},signed=True)
        for o in self.s['orders']:
            if not o.get('order_id') or o.get('fills_complete'):continue
            fills=self.client.get('/fapi/v1/userTrades',{'symbol':self.v['symbol'],'orderId':o['order_id'],'limit':1000},signed=True)
            fills=[{k:r.get(k) for k in ('id','orderId','symbol','side','price','qty','quoteQty','commission','commissionAsset','realizedPnl','time')}
                   for r in fills if str(r.get('orderId'))==str(o['order_id'])]
            o['fills']=fills
            o['fills_complete']=sum((Decimal(str(r['qty'])) for r in fills),Decimal(0))==Decimal(o.get('executed_qty','0'))
        self.save()

    def finish(self,reason):
        self.s['phase']='stopping';self.event(reason)
        self.reconcile_orders(allow_pending=True)
        account,qty,opened=self.snapshot(allow_pending=True)
        for o in opened:
            self.client.auth('DELETE','/fapi/v1/order',{'symbol':self.v['symbol'],'origClientOrderId':o['clientOrderId']})
        self.reconcile_orders(allow_pending=True);account,qty,opened=self.snapshot(allow_pending=True)
        if opened:raise ValueError('撤单尚未确认，请人工检查模拟盘')
        if qty and self.v['stop_action']=='close':
            self.submit('SELL' if qty>0 else 'BUY',abs(qty),self.s['watermark'],'stop',True)
            account,qty,_=self.snapshot()
            if qty:raise ValueError('停止时平仓未确认，请检查模拟盘')
        self.last_income=0;self.collect_receipts(self.now())
        self.s['phase']='stopped';self.s['stop_reason']=reason;self.save()
        self.progress('在线模拟任务已停止','已核对订单；仓位按启动时选择处理')

    def run(self):
        with FileLock(str(self.folder/'.runner.lock'),timeout=0):
            try:
                self.bootstrap()
                if self.v.get('resume_stop'):atomic_json(self.job/'stop.json',{'reason':'恢复对账并停止'})
                while True:
                    if (self.job/'stop.json').exists():self.finish('用户请求停止');break
                    bars,now=self.closed_bars()
                    if now>=self.s['created_ms']+self.v['duration_minutes']*60000:
                        self.finish('达到设定运行时长');break
                    if len(self.s['orders'])>=self.v['max_orders']:
                        self.finish('达到委托次数上限');break
                    self.snapshot();self.process_bar(bars,now);self.collect_receipts(now)
                    self.s['samples'].append({'time':now,**self.s['account'],'position_qty':self.s['expected_qty']})
                    self.s['samples']=self.s['samples'][-2000:];self.save()
                    self.progress('在线模拟盘运行中','等待完整K线；订单、仓位与资金由币安返回')
                    for _ in range(self.v['poll_seconds']):
                        if (self.job/'stop.json').exists():break
                        time.sleep(1)
            except Exception as exc:
                self.s['phase']='attention';self.s['error']=str(exc)[:600]
                self.event('任务暂停，需要核对：'+self.s['error'])
                self.progress('在线任务需要核对',self.s['error'])
        return {'session_id':self.s['id'],'phase':self.s['phase'],'error':self.s.get('error'),
                'note':'订单与资金来自币安模拟盘，未使用实盘接口'}


def execute(settings,job):return OnlineRunner(settings,job).run()


def sessions(value):
    from job_manager import job_state
    if value.get('id'):
        s=load_session(value['id']);s=dict(s)
        s.pop('key_fingerprint',None)
        s['job']=job_state(ROOT/'jobs'/s['job_id'])
        return s
    out=[]
    for p in sorted(SESSIONS.glob('*/state.json'),key=lambda p:p.stat().st_mtime,reverse=True):
        try:
            s=json.loads(p.read_text(encoding='utf-8'));j=job_state(ROOT/'jobs'/s['job_id'])
            out.append({'id':s['id'],'job_id':s['job_id'],'phase':s['phase'],'job_status':j['status'],
                        'symbol':s['settings']['symbol'],'updated_at':s.get('updated_at'),'orders':len(s['orders'])})
        except Exception:continue
    return {'sessions':out,'ready':ready()}
