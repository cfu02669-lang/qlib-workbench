"""Historical whole-market shared-account portfolios from single-symbol rule code."""
from pathlib import Path
import inspect,math
from copy import copy
from unittest.mock import patch
import numpy as np
import pandas as pd
from qlib.strategy.base import BaseStrategy
from qlib.backtest.decision import Order,TradeDecisionWO
from qlib.data import D


def historical_universe(provider,start,end):
    spans={}
    for line in (Path(provider)/'instruments/all.txt').read_text().splitlines():
        code,a,b=line.split()
        if not code.startswith(('SH','SZ','BJ')):continue
        if a<=end and b>=start:spans[code]=(a,b)
    if not spans:raise ValueError('当前区间没有可用A股')
    return spans


def override_single_strategy(cls,kwargs,stock):
    options=dict(kwargs);options['stock']=stock
    try:strategy=cls(**options)
    except TypeError as e:raise ValueError('此策略需要接受stock构造参数才能使用页面标的选择；请将股票参数写为__init__(self, stock=..., **kwargs)') from e
    if str(getattr(strategy,'stock','')).upper()!=stock:raise ValueError('策略未按stock参数设置self.stock，无法可靠切换标的')
    return strategy,[stock]


def cap_orders(orders,position,exchange,start,end,eligible,max_positions,max_weight,previous):
    """One cash budget, finite long-only inventory, sell orders before buy orders."""
    held={c for c in position.get_stock_list() if position.get_stock_amount(c)>0}
    cash=max(0.,float(position.get_cash()));equity=float(position.calculate_value())
    allocated={};sell_available={c:position.get_stock_amount(c) for c in held};result=[]
    for order in sorted(orders,key=lambda o:(0 if o.direction==Order.SELL else 1,o.stock_id)):
        if not np.isfinite(order.amount) or order.amount<=0:raise ValueError('策略订单数量必须为有限正数')
        c=order.stock_id
        if order.direction==Order.SELL:
            order.amount=min(order.amount,sell_available.get(c,0.));sell_available[c]=max(0.,sell_available.get(c,0.)-order.amount)
        elif order.direction==Order.BUY:
            if c not in eligible or (c not in held and len(held)>=max_positions):continue
            price=exchange.get_deal_price(stock_id=c,start_time=start,end_time=end,direction=Order.BUY)
            if price is None or not np.isfinite(price) or price<=0:continue
            factor=exchange.get_factor(stock_id=c,start_time=start,end_time=end)
            if factor is None or not np.isfinite(factor) or factor<=0:continue
            prior=float(previous.get(c,np.nan))
            if not np.isfinite(prior) or prior<=0:continue
            current=position.get_stock_amount(c)*prior if c in position.get_stock_list() else 0.
            budget=min(cash,max(0.,equity*max_weight-current-allocated.get(c,0.)))
            amount=max(0.,budget-exchange.min_cost)/(float(price)*(1+exchange.open_cost))
            order.amount=exchange.round_amount_by_trade_unit(min(order.amount,amount),factor)
            cost=order.amount*float(price)*(1+exchange.open_cost)+exchange.min_cost
            if order.amount<=0 or cost>cash+1e-7:continue
            allocated[c]=allocated.get(c,0.)+order.amount*float(price);cash-=cost;held.add(c)
        else:raise ValueError('全市场单股逻辑适配器仅支持股票多头买卖')
        if order.amount>0:result.append(order)
    return result


class MarketStrategy(BaseStrategy):
    def __init__(self,cls,kwargs,spans,history_start,research_start,end,max_positions=5,max_weight=.2,fast_ma=False):
        self.cls=cls;self.kwargs=kwargs;self.spans=spans;self.codes=sorted(spans);self.history_start=history_start
        self.research_start=research_start;self.end=end;self.max_positions=max_positions;self.max_weight=max_weight
        self.fast_ma=fast_ma;self.children={};self.targets={};self.signal_log=[];self.cross_counts={'golden':0,'death':0};self._close=None
        super().__init__()
    def prepare(self):
        if self._close is not None:return
        print('加载全市场历史信号面板',len(self.codes),'只',flush=True)
        self.calendar=pd.DatetimeIndex(D.calendar(freq='day'))
        panel=D.features(self.codes,['$close'],start_time=self.history_start,end_time=self.end,freq='day')
        self._close=panel['$close'].unstack('instrument').reindex(columns=self.codes)
        if self.fast_ma:
            short=self.kwargs.get('short_window',5);long=self.kwargs.get('long_window',20)
            self.fast=self._close.rolling(short,min_periods=short).mean();self.slow=self._close.rolling(long,min_periods=long).mean()
            self.cross=((self.fast.shift(1)<=self.slow.shift(1))&(self.fast>self.slow)).astype('int8')-((self.fast.shift(1)>=self.slow.shift(1))&(self.fast<self.slow)).astype('int8')
    def _cached_features(self,original,instruments,fields,start_time=None,end_time=None,freq='day',**kwargs):
        if isinstance(instruments,(list,tuple)) and len(instruments)==1 and fields==['$close'] and freq=='day' and instruments[0] in self._close and start_time is not None and end_time is not None and pd.Timestamp(start_time)>=self._close.index[0] and pd.Timestamp(end_time)<=self._close.index[-1]:
            series=self._close[instruments[0]].loc[start_time:end_time]
            index=pd.MultiIndex.from_arrays([[instruments[0]]*len(series),series.index],names=['instrument','datetime'])
            return pd.DataFrame({'$close':series.to_numpy()},index=index)
        return original(instruments,fields,start_time=start_time,end_time=end_time,freq=freq,**kwargs)
    def generate_trade_decision(self,execute_result=None):
        self.prepare();start,end=self.trade_calendar.get_step_time();day=pd.Timestamp(start).strftime('%Y-%m-%d')
        stop=self.calendar.searchsorted(pd.Timestamp(start).normalize())
        if stop<1:return TradeDecisionWO([],self)
        signal_day=self.calendar[stop-1]
        eligible={c for c,(a,b) in self.spans.items() if a<=day<=b};position=self.trade_position;exchange=self.trade_exchange
        stale=[c for c in position.get_stock_list() if position.get_stock_amount(c)>0 and (c not in self.spans or day>self.spans[c][1])]
        if stale:raise ValueError('全市场持仓已超出本库有效行情区间，缺少可靠后续估值或结算：'+','.join(stale))
        if signal_day not in self._close.index:return TradeDecisionWO([],self)
        previous=self._close.loc[signal_day];orders=[];logs={}
        if self.fast_ma:
            row=self.cross.loc[signal_day]
            active_cross=row.reindex(sorted(eligible)).fillna(0)
            self.cross_counts['golden']+=int(active_cross.gt(0).sum());self.cross_counts['death']+=int(active_cross.lt(0).sum())
            for c in eligible:
                cross=int(row.get(c,0))
                if cross:self.targets[c]=cross>0
                held=position.get_stock_amount(c) if c in position.get_stock_list() else 0.
                target=self.targets.get(c,False)
                if (target and held>0) or (not target and held<=0):continue
                direction=Order.BUY if target else Order.SELL
                if not exchange.is_stock_tradable(stock_id=c,start_time=start,end_time=end,direction=direction):continue
                price=previous.get(c,np.nan)
                if not np.isfinite(price) or price<=0:continue
                amount=held if direction==Order.SELL else max(0.,position.get_cash()*self.kwargs.get('risk_degree',.95)-exchange.min_cost)/(price*(1+exchange.open_cost))
                factor=exchange.get_factor(stock_id=c,start_time=start,end_time=end)
                if factor is None or not np.isfinite(factor) or factor<=0:continue
                amount=exchange.round_amount_by_trade_unit(amount,factor)
                if amount>0:
                    o=Order(stock_id=c,amount=amount,start_time=start,end_time=end,direction=direction);o.reason='全市场逐股日均线持仓目标';orders.append(o)
                    logs[c]={'symbol':c,'trade_date':str(start),'signal_date':str(signal_day),'cross':cross,'target_long':target,'short_ma':self.fast.at[signal_day,c],'long_ma':self.slow.at[signal_day,c]}
        else:
            original=D.features
            with patch.object(D,'features',lambda *a,**kw:self._cached_features(original,*a,**kw)):
                for c in sorted(eligible|set(position.get_stock_list())):
                    if c not in self.children:
                        child,_=override_single_strategy(self.cls,self.kwargs,c);child.reset(level_infra=self.level_infra,common_infra=self.common_infra);self.children[c]=child
                    child=self.children[c]
                    result=child.generate_trade_decision(execute_result=[x for x in (execute_result or []) if x[0].stock_id==c])
                    if not hasattr(result,'get_decision'):raise ValueError('全市场适配仅支持日频TradeDecisionWO策略')
                    generated=result.get_decision()
                    for o in generated:
                        if o.stock_id!=c:raise ValueError('全市场单股策略不能下单其他标的，请将逻辑绑定self.stock')
                    orders.extend(generated)
                    if getattr(child,'signal_log',None):logs[c]=dict(child.signal_log[-1],symbol=c);child.signal_log.clear()
        accepted=cap_orders(orders,position,exchange,start,end,eligible,self.max_positions,self.max_weight,previous)
        self.signal_log.extend(logs[o.stock_id] for o in accepted if o.stock_id in logs)
        if stop%20==0:print('全市场回测',day,'当日可用',len(eligible),'候选订单',len(orders),'提交',len(accepted),flush=True)
        return TradeDecisionWO(accepted,self)
    def post_exe_step(self,execute_result):
        for c,child in self.children.items():child.post_exe_step([x for x in (execute_result or []) if x[0].stock_id==c])


def make_market_strategy(cls,kwargs,provider,start,end,max_positions=5,max_weight=.2,fast_ma=False):
    if isinstance(max_positions,bool) or not math.isfinite(float(max_positions)) or float(max_positions)!=int(max_positions) or not 1<=int(max_positions)<=1000 or not math.isfinite(float(max_weight)) or not 0<float(max_weight)<=1:raise ValueError('全市场持仓数量或单股预算比例无效')
    spans=historical_universe(provider,start,end)
    # Validate the contract before expensive quote loading.
    override_single_strategy(cls,kwargs,next(iter(sorted(spans))))
    calendar=pd.DatetimeIndex(pd.to_datetime((Path(provider)/'calendars/day.txt').read_text().splitlines()))
    warmup=max(int(kwargs.get('long_window',20))+1,int(kwargs.get('warmup_sessions',100)))+5
    first=max(0,calendar.searchsorted(pd.Timestamp(start))-warmup)
    history_start=kwargs.get('history_start') or str(calendar[first].date())
    strategy=MarketStrategy(cls,kwargs,spans,history_start,start,end,int(max_positions),float(max_weight),fast_ma=fast_ma)
    return strategy,sorted(spans),{'mode':'all','historical_universe':True,'universe_count':len(spans),'max_positions':int(max_positions),'max_weight':float(max_weight),'allocation':'shared_cash_capped_long_only; no anticipated sell proceeds; code order deterministic'}
