"""Source-limit execution and unresolved-terminal-value guards for the BigQuant stock database.

This module never uses future delist information to select or liquidate stocks.
A known delisting reached while stock remains held stops valuation, rather than
inventing cash recovery or silently carrying stale marks into a completed report.
"""
from copy import deepcopy
from pathlib import Path
import numpy as np
import pandas as pd
from qlib.backtest.exchange import Exchange
from qlib.backtest.executor import SimulatorExecutor
from qlib.backtest.decision import Order
from data_access import source_status, read_bigquant_table

VERSION = 'bigquant-execution-2'


def is_bigquant(provider):
    return source_status(provider).get('database_id') == 'bigquant'


def safe_exchange_kwargs(provider, start, end, options):
    """Return a Qlib get_exchange mapping; native/legacy sources keep their contract."""
    options=deepcopy(options)
    if not is_bigquant(provider):
        return options
    if options.get('exchange'):
        existing=options['exchange']
        if existing.get('module_path')=='safe_execution' and existing.get('class')=='BigQuantExchange':
            return options
        raise ValueError('BigQuant安全回测不接受未经验证的交易所替换')
    options.update(provider=str(Path(provider).resolve()),start_time=str(start),end_time=str(end))
    options.setdefault('freq','day')
    if options['freq']!='day':
        raise ValueError('BigQuant真实限价执行当前仅支持日线')
    return {'exchange':{'class':'BigQuantExchange','module_path':'safe_execution','kwargs':options}}


def configure_execution(provider, portfolio_config):
    """Mutate a PortAnaRecord config, returning a serializable execution policy receipt."""
    if not is_bigquant(provider):
        return {'version':VERSION,'mode':'legacy_source_contract','applied':False}
    b=portfolio_config['backtest']
    b['exchange_kwargs']=safe_exchange_kwargs(provider,b['start_time'],b['end_time'],b.get('exchange_kwargs',{}))
    old=portfolio_config.get('executor',{})
    if old and old.get('class') not in ('SimulatorExecutor','SafeSimulatorExecutor'):
        raise ValueError('BigQuant安全回测只接受带持仓终值检查的日线执行器')
    kwargs=deepcopy(old.get('kwargs',{}));kwargs.setdefault('time_per_step','day');kwargs['generate_portfolio_metrics']=True
    portfolio_config['executor']={'class':'SafeSimulatorExecutor','module_path':'safe_execution','kwargs':kwargs}
    strategy=portfolio_config.get('strategy',{})
    if strategy.get('class')=='TopkDropoutStrategy' and strategy.get('module_path','qlib.contrib.strategy')=='qlib.contrib.strategy':
        strategy.setdefault('kwargs',{})['forbid_all_trade_at_limit']=False
    return {'version':VERSION,'applied':True,'limit_policy':'vendor_raw_daily_limits_at_selected_deal_price',
            'missing_limit_policy':'block_both_directions','delisting_policy':'stop_unresolved_terminal_valuation',
            'settlement_policy':'T+1_stock_inventory','formal_pit_certified':False}


class BigQuantExchange(Exchange):
    def __init__(self,provider,**kwargs):
        if not is_bigquant(provider):raise ValueError('真实个股限价交易所须绑定BigQuant独立库')
        if kwargs.get('freq','day')!='day':raise ValueError('BigQuant安全执行器当前仅支持日线')
        if kwargs.get('extra_quote') is not None:raise ValueError('真实限价回测禁止未验收的附加行情')
        self.provider=str(provider);self._session_day=None;self._session_position=None;self._available={}
        self._limit_rows=None
        # Delist dates are execution metadata only, never a feature or prior filter.
        basic=read_bigquant_table('cn_stock_basic_info',columns=['instrument','delist_date'],provider=provider,raw_audit=True)
        self._delist_dates={row.instrument[-2:]+row.instrument[:6]:pd.Timestamp(row.delist_date).normalize()
                            for row in basic.itertuples() if pd.notna(row.delist_date)}
        super().__init__(**kwargs)

    def _update_limit(self,limit_threshold):
        """Use the selected order price only; the day's close cannot gate an open-price limit."""
        index=self.quote_df.index
        if self._limit_rows is None:
            codes=list(index.get_level_values('instrument').unique())
            vendor_codes=[c[2:]+'.'+c[:2] for c in codes]
            raw=read_bigquant_table('cn_stock_real_bar1d',columns=['date','instrument','upper_limit','lower_limit'],
                filters=[('instrument','in',vendor_codes)],start=self.start_time,end=self.end_time,provider=self.provider)
            if raw.duplicated(['date','instrument']).any():raise ValueError('真实限价表存在重复证券日期')
            raw['instrument']=raw.instrument.str[-2:]+raw.instrument.str[:6]
            self._limit_rows=raw.set_index(['instrument','date'])[['upper_limit','lower_limit']]
        limits=self._limit_rows.reindex(index)
        factors=self.quote_df['$factor']
        lower=limits.lower_limit;upper=limits.upper_limit
        known=np.isfinite(lower)&np.isfinite(upper)&lower.gt(0)&upper.gt(lower)&np.isfinite(factors)&factors.gt(0)
        for field,price_field,up in [('limit_buy',self.buy_price,True),('limit_sell',self.sell_price,False)]:
            price=self.quote_df[price_field]/factors
            valid=known&np.isfinite(price)&price.gt(0)&price.ge(lower-.0051)&price.le(upper+.0051)
            hit=price.ge(upper-.0051) if up else price.le(lower+.0051)
            self.quote_df[field]=(~valid|hit).astype(bool)
        self.execution_policy={'version':VERSION,'quote_rows':len(index),'missing_or_invalid_limit_rows':int((~known).sum()),
            'limit_policy':'vendor_raw_limits','limit_threshold_overridden':True,'terminal_valuation':'stop','T_plus_1':True}

    def assert_terminal_positions(self,position,day):
        day=pd.Timestamp(day).normalize()
        unresolved=[code for code in position.get_stock_list()
                    if position.get_stock_amount(code)>1e-12 and code in self._delist_dates and day>=self._delist_dates[code]]
        if unresolved:
            raise ValueError('退市持仓缺少经核验的处置或残值，停止净值计算：'+','.join(unresolved)+'；日期 '+str(day.date())+
                '。不能沿用末次价格，也不能凭空按零或现金结算。')

    def begin_session(self,position,day):
        day=pd.Timestamp(day).normalize()
        if self._session_day!=day or self._session_position is not position:
            self._session_day=day;self._session_position=position
            self._available={code:float(position.get_stock_amount(code)) for code in position.get_stock_list()}

    def deal_order(self,order,trade_account=None,position=None,dealt_order_amount=None):
        if dealt_order_amount is None:dealt_order_amount={}
        if trade_account is None:
            # Planning simulations are not authoritative executions and must not consume inventory.
            return super().deal_order(order,trade_account=trade_account,position=position,dealt_order_amount=dealt_order_amount)
        held=trade_account.current_position
        self.assert_terminal_positions(held,order.start_time);self.begin_session(held,order.start_time)
        amount=order.amount
        if order.direction==Order.SELL:
            available=max(0.,self._available.get(order.stock_id,0.))
            if available<=1e-12:
                order.deal_amount=0.;return 0.,0.,np.nan
            order.amount=min(amount,available)
        try:
            result=super().deal_order(order,trade_account=trade_account,position=position,dealt_order_amount=dealt_order_amount)
        finally:order.amount=amount
        if order.direction==Order.SELL:self._available[order.stock_id]=max(0.,self._available.get(order.stock_id,0.)-order.deal_amount)
        return result


class SafeSimulatorExecutor(SimulatorExecutor):
    def _collect_data(self,trade_decision,level=0):
        start,end=self.trade_calendar.get_step_time()
        exchange=self.trade_exchange
        if isinstance(exchange,BigQuantExchange):
            exchange.assert_terminal_positions(self.trade_account.current_position,start)
            exchange.begin_session(self.trade_account.current_position,start)
        result=super()._collect_data(trade_decision,level)
        if isinstance(exchange,BigQuantExchange):exchange.assert_terminal_positions(self.trade_account.current_position,end)
        return result
