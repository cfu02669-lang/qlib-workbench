"""Qlib native scheduling/SimulatorExecutor with explicit isolated-futures accounting.

Not the venue's risk engine: static user MMR, full liquidation, no ADL/tier history.
"""
from decimal import Decimal, ROUND_DOWN
import datetime as dt
import hashlib
import json
import math
from pathlib import Path

import pandas as pd
import qlib
from qlib.backtest import collect_data_loop
from qlib.backtest.account import Account
from qlib.backtest.decision import Order, TradeDecisionWO
from qlib.backtest.exchange import Exchange
from qlib.backtest.executor import SimulatorExecutor
from qlib.backtest.utils import CommonInfrastructure
from qlib.data import D
from qlib.strategy.base import BaseStrategy

from binance_history import normalize, download, ROOT, verified_snapshot
from storage import atomic_json
from binance_signals import ma_cross
from binance_strategy import CodeStrategy, context as strategy_context


class FuturesLedger:
    def __init__(self, settings, frame, funding, rules):
        self.v, self.frame, self.rules = settings, frame, rules
        self.wallet = float(settings['cash'])
        self.qty = self.entry = self.margin = 0.
        self.fees = self.funding_pnl = self.realized = self.insurance = 0.
        self.mark = float(frame.iloc[0].mark_close)
        self.liquidated = False
        self.trades, self.funding_events, self.rows = [], [], []
        self.funding = {int(e['time']): e for e in funding}

    def equity(self, mark=None):
        return self.wallet + self.qty * ((self.mark if mark is None else mark) - self.entry)

    def available(self): return max(0., self.wallet - self.margin)

    def liquidation_price(self):
        if not self.qty: return None
        q, mmr = abs(self.qty), self.v['maintenance_rate']
        return ((q*self.entry-self.margin)/(q*(1-mmr)) if self.qty>0
                else (q*self.entry+self.margin)/(q*(1+mmr)))

    def at_risk(self, mark):
        return bool(self.qty and self.margin+self.qty*(mark-self.entry) <= abs(self.qty)*mark*self.v['maintenance_rate'])

    def liquidate(self, mark, reason):
        q, margin = self.qty, self.margin
        if not q: return
        slip = self.v['slippage_bps']/10000
        price = mark*(1-slip if q>0 else 1+slip)
        pnl = q*(price-self.entry)
        fee = min(abs(q)*price*self.v['liquidation_fee'], max(0., margin+pnl))
        insurance = max(0., -margin-(pnl-fee))
        self.wallet += pnl-fee+insurance
        self.realized += pnl; self.fees += fee; self.insurance += insurance
        self.qty = self.entry = self.margin = 0.; self.liquidated = True
        self.trades.append({'time':self.time.isoformat(), 'symbol':self.v['symbol'], 'status':'liquidated',
                            'side':'sell' if q>0 else 'buy', 'quantity':abs(q), 'price':price,
                            'fee':fee, 'realized_pnl':pnl, 'insurance_adjustment':insurance,
                            'wallet':self.wallet, 'reason':reason})

    def begin_bar(self, time):
        self.time = pd.Timestamp(time); self.bar = self.frame.loc[self.time]
        self.mark = float(self.bar.mark_open)
        # Funding at this exact boundary is charged to the carried position before new orders.
        event = self.funding.get(int(self.time.timestamp()*1000))
        if self.at_risk(self.mark): self.liquidate(self.mark, '开盘标记价已触发逐仓维持保证金')
        if event and self.qty:
            flow = -self.qty * event['mark_price'] * event['rate']
            if flow < -self.wallet:
                raise ValueError('资金费超过钱包抵押物，简化逐仓模型无法可靠处理该事件')
            free = self.available()
            self.wallet += flow
            if flow < 0: self.margin -= max(0., -flow-free)
            self.funding_pnl += flow
            event_time = pd.Timestamp(event.get('source_time',event['time']),unit='ms').isoformat()
            self.funding_events.append({**event, 'datetime':event_time, 'quantity':self.qty,
                                        'cash_flow':flow, 'wallet':self.wallet, 'isolated_margin':self.margin})
            if self.at_risk(event['mark_price']): self.liquidate(event['mark_price'], '资金费扣减后保证金不足')

    def order(self, order):
        order.factor = 1.; order.deal_amount = 0.
        if self.liquidated: return 0., 0., float('nan')
        step = Decimal(str(self.rules['step_size']))
        # Order amounts originate in float Qlib objects. Absorb only tiny
        # step noise, so 0.021 - 0.010 does not become ten instead of eleven lots.
        units = Decimal(str(order.amount))/step
        amount = float((units+Decimal('1e-10')).to_integral_value(rounding=ROUND_DOWN)*step)
        delta = amount if order.direction == Order.BUY else -amount
        reducing = bool(self.qty and delta*self.qty < 0)
        if reducing:
            amount = min(amount, abs(self.qty)); delta = math.copysign(amount, delta)
        slip = self.v['slippage_bps']/10000
        price = float(self.bar.open)*(1+slip if delta>0 else 1-slip)
        notional = amount*price; fee = notional*self.v['fee_rate']
        reason = None
        if amount < self.rules['min_qty'] or amount > self.rules['max_qty'] or amount <= 0:
            reason = '不满足下载时的数量规则'
        elif not reducing and notional < self.rules['min_notional']:
            reason = '不满足下载时的最低名义金额'
        elif not reducing and notional/self.v['leverage']+fee > self.available():
            reason = '开仓保证金和手续费超过可用余额'
        if reason:
            self.trades.append({'time':self.time.isoformat(), 'symbol':self.v['symbol'], 'status':'rejected',
                                'side':'buy' if delta>0 else 'sell', 'quantity':amount, 'reason':reason})
            return 0., 0., price
        pnl = 0.
        if reducing:
            pnl = math.copysign(amount, self.qty)*(price-self.entry)
            self.margin *= max(0., 1-amount/abs(self.qty))
            self.qty = float(((Decimal(str(self.qty))+Decimal(str(delta)))/step).to_integral_value()*step)
            if not self.qty: self.entry=self.margin=0.
        else:
            total = abs(self.qty)+amount
            self.entry = (abs(self.qty)*self.entry+amount*price)/total
            self.qty = float(((Decimal(str(self.qty))+Decimal(str(delta)))/step).to_integral_value()*step)
            self.margin += notional/self.v['leverage']
        self.wallet += pnl-fee; self.realized += pnl; self.fees += fee
        order.deal_amount = amount
        self.trades.append({'time':self.time.isoformat(), 'symbol':self.v['symbol'], 'status':'filled',
                            'side':'buy' if delta>0 else 'sell', 'quantity':amount, 'price':price, 'fee':fee,
                            'realized_pnl':pnl, 'wallet':self.wallet, 'isolated_margin':self.margin,
                            'position_qty':self.qty, 'reason':'Qlib策略订单，当前K线开盘价加不利滑点'})
        return notional, fee, price

    def end_bar(self):
        if self.qty:
            trigger = self.liquidation_price()
            if self.qty>0 and self.bar.mark_low<=trigger:
                self.liquidate(trigger, '标记价最低价触发强平，按阈值加不利滑点模拟')
            elif self.qty<0 and self.bar.mark_high>=trigger:
                self.liquidate(trigger, '标记价最高价触发强平，按阈值加不利滑点模拟')
        self.mark = float(self.bar.mark_close)
        if self.at_risk(self.mark): self.liquidate(self.mark, '收盘标记价触发强平')
        equity = self.equity()
        expected = self.v['cash']+self.realized-self.fees+self.funding_pnl+self.insurance
        if not math.isclose(self.wallet, expected, rel_tol=1e-10, abs_tol=1e-7): raise RuntimeError('合约钱包账务不平')
        self.rows.append({'datetime':self.time.isoformat(), 'wallet':self.wallet, 'equity':equity,
                          'unrealized_pnl':equity-self.wallet, 'isolated_margin':self.margin,
                          'available_balance':self.available(), 'position_qty':self.qty, 'entry_price':self.entry,
                          'mark_price':self.mark, 'liquidation_price':self.liquidation_price(),
                          'fees':self.fees, 'funding_pnl':self.funding_pnl, 'realized_pnl':self.realized,
                          'insurance_adjustment':self.insurance, 'liquidated':self.liquidated})
        if len(self.rows)%250==0 and hasattr(self,'progress'):
            self.progress('backtest','Qlib原生调度合约回测',f'已处理{len(self.rows)}根K线')


class FuturesAccount(Account):
    def __init__(self, ledger):
        self.ledger = ledger
        super().__init__(init_cash=ledger.v['cash'], port_metr_enabled=False)

    def get_cash(self): return self.ledger.available()

    def update_bar_end(self, *args, **kwargs):
        # Native stock portfolio metrics are intentionally replaced by futures equity.
        self.ledger.end_bar()


class FuturesExchange(Exchange):
    def __init__(self, ledger): self.ledger = ledger

    def deal_order(self, order, trade_account=None, position=None, dealt_order_amount=None):
        return self.ledger.order(order)


class FuturesExecutor(SimulatorExecutor):
    def __init__(self, ledger, **kwargs):
        self.ledger = ledger
        super().__init__(generate_portfolio_metrics=False, **kwargs)

    def _collect_data(self, trade_decision, level=0):
        start, _ = self.trade_calendar.get_step_time()
        self.ledger.begin_bar(start)
        return super()._collect_data(trade_decision, level)


class FuturesMAStrategy(BaseStrategy):
    def __init__(self, ledger):
        self.ledger = ledger; self.signal_log = []
        super().__init__()

    def generate_trade_decision(self, execute_result=None):
        v, ledger = self.ledger.v, self.ledger
        start, end = self.trade_calendar.get_step_time()
        if ledger.liquidated: return TradeDecisionWO([], self)
        previous = self.trade_calendar.get_step_time(shift=1)[0]
        frame = D.features([v['symbol']], ['$close'], end_time=previous, freq=v['freq'])
        prices = frame['$close'].dropna().tail(v['long_window']+1).astype(float)
        if len(prices) < v['long_window']+1: raise ValueError('均线预热数据不足')
        s, l = v['short_window'], v['long_window']
        cross = ma_cross(prices,s,l)
        target = cross if cross and (cross>0 or v['direction']=='both') else 0
        orders = []
        if cross:
            if ledger.qty:
                orders.append(Order(stock_id=v['symbol'], amount=abs(ledger.qty), start_time=start, end_time=end, direction=Order.SELL if ledger.qty>0 else Order.BUY))
            if target:
                amount = max(0.,ledger.equity())*v['margin_fraction']*v['leverage']/float(prices.iloc[-1])
                orders.append(Order(stock_id=v['symbol'], amount=amount, start_time=start, end_time=end, direction=Order.BUY if target>0 else Order.SELL))
        self.signal_log.append({'time':pd.Timestamp(start).isoformat(), 'signal_time':pd.Timestamp(previous).isoformat(),
                                'cross':cross, 'target_side':target if cross else None})
        return TradeDecisionWO(orders, self)


class FuturesCodeStrategy(BaseStrategy):
    def __init__(self,ledger,folder):
        self.ledger=ledger;self.signal_log=[];self.state={}
        self.code=CodeStrategy(ledger.v,folder)
        super().__init__()

    def generate_trade_decision(self,execute_result=None):
        ledger=self.ledger;v=ledger.v
        start,end=self.trade_calendar.get_step_time()
        if ledger.liquidated:return TradeDecisionWO([],self)
        previous=self.trade_calendar.get_step_time(shift=1)[0]
        history=ledger.frame.loc[:previous].tail(v['history_bars'])
        step=v['step_ms']
        if len(history)<v['history_bars']:raise ValueError('自由代码历史窗口预热不足')
        if any((history.index[i+1]-history.index[i]).total_seconds()*1000!=step for i in range(len(history)-1)):
            raise ValueError('策略历史K线不连续')
        bars=[[int(t.timestamp()*1000),r.open,r.high,r.low,r.close,r.volume,int(t.timestamp()*1000)+step-1] for t,r in history.iterrows()]
        reference=float(history.iloc[-1].close)
        budget=max(0.,ledger.equity())*v['margin_fraction']*v['leverage']
        ctx=strategy_context(bars,v,equity=ledger.equity(),wallet=ledger.wallet,position_qty=ledger.qty,entry_price=ledger.entry,
                             max_notional=budget,fee_rate=v['fee_rate'],slippage_bps=v['slippage_bps'])
        result=self.code.decide(ctx,self.state);self.state=result['state'];target=result['target'];orders=[]
        if target is not None:
            desired=budget*target/reference
            step_size=Decimal(str(ledger.rules['step_size']))
            desired=math.copysign(float((Decimal(str(abs(desired)))/step_size).to_integral_value(rounding=ROUND_DOWN)*step_size),desired)
            current=ledger.qty
            def order(delta):
                if abs(delta)>1e-10:orders.append(Order(stock_id=v['symbol'],amount=abs(delta),start_time=start,end_time=end,direction=Order.BUY if delta>0 else Order.SELL))
            if desired*current<0:order(-current);order(desired)
            else:order(desired-current)
        self.signal_log.append({'time':pd.Timestamp(start).isoformat(),'signal_time':pd.Timestamp(previous).isoformat(),
                                'target':target,'reason':result['reason'],'metrics':json.dumps(result['metrics'],ensure_ascii=False)})
        return TradeDecisionWO(orders,self)


def execute(settings, job_folder, snapshot=None):
    v = normalize(settings); job = Path(job_folder)
    implementation = {n:(ROOT/n).read_bytes() for n in ('binance_history.py','binance_futures_backtest.py','binance_signals.py')}
    if v.get('strategy_code'):
        implementation['strategy.py']=v['strategy_code'].encode('utf-8')
        implementation['binance_strategy.py']=Path(__file__).with_name('binance_strategy.py').read_bytes()
    def progress(stage,title,detail=''):
        atomic_json(job/'progress.json', {'stage':stage,'title':title,'detail':detail,
                    'updated_at':dt.datetime.now(dt.timezone.utc).isoformat()})
        print(title, detail, flush=True)
    if v.get('snapshot_id'):snapshot=ROOT/'data/binance_snapshots'/v['snapshot_id']
    if snapshot is None:
        provider = ROOT/'data/binance_snapshots'/job.name
        frame, funding, source = download(v, provider, progress)
    else:
        provider = Path(snapshot)
        frame, funding, source = verified_snapshot(provider, v)
        if v['end_ms'] - v['start_ms'] >= 86400000 and not any(
                v['start_ms'] <= e['time'] < v['end_ms'] + v['step_ms'] for e in funding):
            raise ValueError('超过一天区间未取得资金费记录，不能按零资金费发布结果')
        warmup=pd.Timestamp(v['start'])-pd.Timedelta(milliseconds=(v['long_window']+2)*v['step_ms'])
        boundary=pd.Timestamp(v['end'])+pd.Timedelta(milliseconds=v['step_ms'])
        if frame.index[0]>warmup or frame.index[-1]<boundary:
            raise ValueError('本地快照不足以覆盖预热、回测区间和末端边界，请调整日期或下载新快照')
    qlib.init(provider_uri=str(provider), region='us', kernels=1, expression_cache=None, dataset_cache=None,
              feature_provider={'class':'BinanceFeatureProvider','module_path':'binance_history'})
    ledger = FuturesLedger(v, frame, funding, source['rules'])
    ledger.progress = progress
    account = FuturesAccount(ledger); exchange = FuturesExchange(ledger)
    infra = CommonInfrastructure(trade_account=account, trade_exchange=exchange)
    strategy = FuturesCodeStrategy(ledger,job) if v.get('strategy_code') else FuturesMAStrategy(ledger)
    strategy.reset_common_infra(infra)
    executor = FuturesExecutor(ledger, time_per_step=v['freq'], common_infra=infra)
    progress('backtest','Qlib原生调度合约回测','逐仓保证金、真实资金费事件、标记价强平')
    for _ in collect_data_loop(v['start'], v['end'], strategy, executor): pass
    if not ledger.rows: raise ValueError('Qlib未产生合约回测记录')
    report = pd.DataFrame(ledger.rows)
    equity = report.equity
    peak = equity.cummax().clip(lower=v['cash'])
    summary = {'id':job.name, 'market':'usdm', 'environment':v['environment'], 'symbol':v['symbol'],
               'interval':v['interval'], 'start':v['start'], 'end':v['end'], 'bars':len(report),
               'initial_cash':v['cash'], 'final_equity':float(equity.iloc[-1]),
               'net_return':float(equity.iloc[-1]/v['cash']-1), 'max_drawdown':float((equity/peak-1).min()),
               'fees':ledger.fees, 'funding_pnl':ledger.funding_pnl, 'realized_pnl':ledger.realized,
               'unrealized_pnl':ledger.equity()-ledger.wallet, 'insurance_adjustment':ledger.insurance,
               'liquidated':ledger.liquidated, 'filled_orders':sum(t['status']=='filled' for t in ledger.trades),
               'rejected_orders':sum(t['status']=='rejected' for t in ledger.trades),
               'engine':'qlib.collect_data_loop + SimulatorExecutor + FuturesAccount/FuturesExchange',
               'qlib_version':qlib.__version__, 'settings':v, 'provider':str(provider), 'source':source,
               'implementation_sha256':{n:hashlib.sha256(content).hexdigest() for n,content in implementation.items()},
               'assumptions':['单合约USDT线性永续，逐仓、单向持仓；无全仓、多资产、ADL或分档部分强平',
                   '维持保证金率与强平费率为用户静态假设；数量规则是下载时快照，未认证历史版本',
                   '自由代码仅获得之前已完成K线，当前开盘加不利滑点成交；历史无代码任务保留双均线逻辑',
                   '边界顺序：开盘标记价强平检查→原持仓资金费→新订单；盘中强平用标记K线极值与阈值近似',
                   '资金费首秒内毫秒偏移保留原时间并归入开盘结算；新订单视为结算后执行，价格仍按开盘近似',
                   '订单按开盘价加静态不利滑点整笔成交，不模拟盘口深度、排队、部分成交或实时延迟',
                   '强平费不超过剩余逐仓权益；穿仓由单独insurance_adjustment表示，强平后停止开仓',
                   '期末保留未平持仓并按标记价估值，未将浮亏隐藏为已实现盈利；不调用账户或下单API']}
    out = ROOT/'results/binance_usdm'/job.name; out.mkdir(parents=True,exist_ok=False)
    report.to_csv(out/'report.csv',index=False)
    pd.DataFrame(ledger.trades,columns=['time','symbol','status','side','quantity','price','fee','realized_pnl',
        'wallet','isolated_margin','position_qty','insurance_adjustment','reason']).to_csv(out/'trades.csv',index=False)
    pd.DataFrame(ledger.funding_events,columns=['time','source_time','offset_ms','datetime','rate','mark_price','quantity','cash_flow',
        'wallet','isolated_margin']).to_csv(out/'funding.csv',index=False)
    pd.DataFrame(strategy.signal_log).to_csv(out/'signals.csv',index=False)
    daily = report.copy(); daily['date']=pd.to_datetime(daily.datetime).dt.strftime('%Y-%m-%d')
    daily = daily.groupby('date',sort=True).last().reset_index()
    daily['daily_pnl']=daily.equity.diff().fillna(daily.equity-v['cash'])
    daily.to_csv(out/'daily.csv',index=False)
    for name, content in implementation.items(): (out/name).write_bytes(content)
    atomic_json(out/'summary.json',summary)
    progress('complete','币安合约回测完成',f'{len(report)}根K线；{summary["filled_orders"]}笔成交')
    return {'run_id':'binance:'+job.name, 'summary':summary}


def results(value):
    root = ROOT/'results/binance_usdm'
    ident = value.get('id')
    if ident:
        if not isinstance(ident,str) or not ident.isalnum(): raise ValueError('无效合约回测ID')
        folder = root/ident
        summary = json.loads((folder/'summary.json').read_text(encoding='utf-8'))
        return {'summary':summary, 'report':pd.read_csv(folder/'report.csv').fillna('').to_dict('records'),
                'trades':pd.read_csv(folder/'trades.csv').fillna('').to_dict('records'),
                'funding':pd.read_csv(folder/'funding.csv').fillna('').to_dict('records'),
                'daily':pd.read_csv(folder/'daily.csv').fillna('').to_dict('records')}
    items, errors = [], []
    for p in sorted(root.glob('*/summary.json'),key=lambda p:p.stat().st_mtime,reverse=True):
        try:
            s=json.loads(p.read_text(encoding='utf-8'))
            items.append({k:s[k] for k in ('id','symbol','environment','interval','start','end','net_return','max_drawdown','filled_orders','liquidated')})
        except Exception: errors.append(p.parent.name)
    return {'runs':items, 'invalid_records':errors}
