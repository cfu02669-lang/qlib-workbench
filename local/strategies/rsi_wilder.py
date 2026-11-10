"""Exact Wilder RSI signal translation; daily close signal, next-open Qlib execution.

RSI uses source-adjusted $close. Set history_start to match the original bars'
first date exactly; otherwise window+1 sessions before research_start are used.
Cash, fees and corporate-action accounting remain Qlib engine assumptions.
"""
from numbers import Integral
import numpy as np
import pandas as pd
from qlib.data import D
from qlib.strategy.base import BaseStrategy
from qlib.backtest.decision import Order, TradeDecisionWO


class SchemaError(ValueError):
    """Input schema error; standalone equivalent without FactorLab dependency."""


def wilder_average(values, window):
    """Arithmetic seed of n consecutive values, then alpha=1/n; gaps reset."""
    if isinstance(window, bool) or not isinstance(window, Integral) or window < 2:
        raise ValueError('window must be an integer >= 2')
    values = pd.Series(values, dtype=float)
    if np.isinf(values).any():
        raise SchemaError('indicator observations cannot contain infinity')
    output = np.full(len(values), np.nan)
    seed, state = [], np.nan
    for i, value in enumerate(values):
        if pd.isna(value):
            seed, state = [], np.nan
        elif pd.isna(state):
            seed.append(value)
            if len(seed) == window:
                state = float(np.mean(seed))
                output[i] = state
        else:
            state += (value - state) / window
            output[i] = state
    return pd.Series(output, index=values.index)


def wilder_rsi(close, window=14):
    """n changes seed RSI; flat=50, only gains=100, only losses=0; gaps reset."""
    close = pd.Series(close, dtype=float)
    delta = close.diff()
    gain = wilder_average(delta.clip(lower=0), window)
    loss = wilder_average(-delta.clip(upper=0), window)
    denominator = gain + loss
    result = 100 * gain / denominator.where(denominator.ne(0))
    return result.mask(denominator.eq(0), 50.0)


def rsi_signal_table(close, start, end, window=14, oversold=30.0,
                     overbought=70.0, exit_rule='overbought', max_weight=1.0):
    """Translate the supplied intent loop, including sell priority and NaN hold."""
    if not 0 < oversold < 50 < overbought < 100:
        raise ValueError('require 0 < oversold < 50 < overbought < 100')
    if exit_rule not in ('overbought', 'midline'):
        raise ValueError('exit_rule must be overbought or midline')
    if not np.isfinite(max_weight) or not 0 < max_weight <= 1:
        raise ValueError('max_weight must be in (0,1]')
    close = pd.Series(close, dtype=float)
    if not isinstance(close.index, pd.DatetimeIndex) or not close.index.is_unique or not close.index.is_monotonic_increasing:
        raise ValueError('close requires an ordered, unique DatetimeIndex')
    rsi = wilder_rsi(close, window)
    buy = (rsi.shift(1) <= oversold) & (rsi > oversold)
    level = overbought if exit_rule == 'overbought' else 50.0
    sell = (rsi.shift(1) >= level) & (rsi < level)
    result = pd.DataFrame({'rsi': rsi, 'signal': 'hold',
                           'target_weight': np.nan, 'exit_reason': ''})
    active = False  # No warmup intent is carried into the research period.
    for day in result.index[(result.index >= pd.Timestamp(start)) & (result.index <= pd.Timestamp(end))]:
        if bool(sell.loc[day]):
            result.loc[day, ['signal', 'target_weight', 'exit_reason']] = ['sell', 0.0, 'rule_exit']
            active = False
        elif bool(buy.loc[day]) and not active:
            result.loc[day, ['signal', 'target_weight']] = ['buy', max_weight]
            active = True
    return result.loc[pd.Timestamp(start):pd.Timestamp(end)].copy()


class RSIStrategy(BaseStrategy):
    STRATEGY_KIND = 'rsi'
    ACCEPTS_RESEARCH_CONTEXT = True

    def __init__(self, stock='SH601857', window=14, oversold=30.0,
                 overbought=70.0, exit_rule='overbought', max_weight=None,
                 research_start=None, research_end=None, history_start=None,
                 warmup_sessions=None, risk_degree=None,
                 short_window=None, long_window=None, **kwargs):
        # short_window/long_window are accepted only for the existing web ABI.
        # They do not participate in RSI calculations.
        if isinstance(window, bool) or not isinstance(window, Integral) or window < 2:
            raise ValueError('window must be an integer >= 2')
        self.stock = str(stock).upper()
        if '.' in self.stock:
            number, exchange = self.stock.split('.')
            self.stock = exchange + number
        self.window, self.oversold, self.overbought = int(window), float(oversold), float(overbought)
        self.exit_rule = exit_rule
        self.max_weight = float(max_weight if max_weight is not None else risk_degree if risk_degree is not None else 1.0)
        if not 0 < self.oversold < 50 < self.overbought < 100 or exit_rule not in ('overbought', 'midline'):
            raise ValueError('invalid RSI thresholds or exit rule')
        if not np.isfinite(self.max_weight) or not 0 < self.max_weight <= 1:
            raise ValueError('max_weight must be in (0,1]')
        if not history_start and warmup_sessions is not None and (isinstance(warmup_sessions, bool) or not isinstance(warmup_sessions, Integral) or warmup_sessions < window + 1):
            raise ValueError('warmup_sessions must be >= window+1')
        self.research_start, self.research_end = research_start, research_end
        self.history_start = history_start
        self.warmup_sessions = int(warmup_sessions or window + 1)
        super().__init__(**kwargs)
        self.reset()

    def reset(self, **kwargs):
        super().reset(**kwargs)
        self.signal_log = []
        self._signals = None
        self._calendar = None
        self._pending = None
        self._intent_date = None

    def _prepare(self, first_execution):
        self._calendar = pd.DatetimeIndex(D.calendar(freq='day'))
        start = pd.Timestamp(self.research_start or first_execution).normalize()
        end = pd.Timestamp(self.research_end or self._calendar[-1]).normalize()
        first = self._calendar.searchsorted(start)
        if self.history_start:
            begin = self._calendar.searchsorted(pd.Timestamp(self.history_start))
        else:
            begin = first - self.warmup_sessions
        if begin < 0 or first - begin < self.window + 1:
            raise ValueError('insufficient RSI warmup before the first research close')
        days = self._calendar[begin:self._calendar.searchsorted(end, side='right')]
        data = D.features([self.stock], ['$close'], start_time=days[0], end_time=days[-1], freq='day')
        closes = data.xs(self.stock, level='instrument')['$close'].reindex(days)
        self._signals = rsi_signal_table(closes, start, end, self.window,
                         self.oversold, self.overbought, self.exit_rule, self.max_weight)
        self.signal_table = self._signals.copy()
        self.signal_table.index.name = 'signal_date'
        self.signal_history_start = days[0].date().isoformat()

    def generate_trade_decision(self, execute_result=None):
        if self.trade_calendar.get_freq() != 'day':
            raise ValueError('RSI supports daily close signals and next_open execution only')
        step = self.trade_calendar.get_trade_step()
        start, end = self.trade_calendar.get_step_time(step)
        day = pd.Timestamp(start).normalize()
        if self._signals is None:
            self._prepare(day)
        offset = self._calendar.searchsorted(day)
        if offset == 0:
            return TradeDecisionWO([], self)
        signal_day = self._calendar[offset - 1]
        record = self._signals.loc[signal_day] if signal_day in self._signals.index else None
        action = record['signal'] if record is not None else 'hold'
        target = record['target_weight'] if record is not None else np.nan
        if pd.notna(target):
            self._pending, self._intent_date = float(target), signal_day
        log = {'trade_date': day.isoformat(), 'signal_date': signal_day.isoformat(),
               'signal_frequency': 'day', 'indicator': 'RSI', 'cross': 0,
               'rsi': float(record.rsi) if record is not None and pd.notna(record.rsi) else None,
               'signal': action, 'target_weight': float(target) if pd.notna(target) else None,
               'exit_reason': record.exit_reason if record is not None else '',
               'pending_target': self._pending,
               'intent_signal_date': self._intent_date.isoformat() if self._intent_date is not None else None}
        self.signal_log.append(log)
        position = self.trade_position
        held = position.get_stock_amount(code=self.stock) if self.stock in position.get_stock_list() else 0.0
        if self._pending is None:
            return TradeDecisionWO([], self)
        # A successful/partial entry consumes the intent; no daily top-up.
        if (self._pending > 0 and held > 0) or (self._pending == 0 and held <= 0):
            self._pending = None
            return TradeDecisionWO([], self)
        direction = Order.BUY if self._pending > 0 else Order.SELL
        exchange = self.trade_exchange
        if not exchange.is_stock_tradable(stock_id=self.stock, start_time=start, end_time=end, direction=direction):
            log['blocked_reason'] = '当日不可交易，保留目标；后续0目标可取消买入'
            return TradeDecisionWO([], self)
        if direction == Order.SELL:
            amount = held
        else:
            # Size at the actual next open. Reserve fees WITHIN the target cash budget.
            price = exchange.get_deal_price(stock_id=self.stock, start_time=start, end_time=end, direction=direction)
            factor = exchange.get_factor(stock_id=self.stock, start_time=start, end_time=end)
            if not np.isfinite(price) or price <= 0 or not np.isfinite(factor) or factor <= 0:
                return TradeDecisionWO([], self)
            budget = position.get_cash() * self._pending
            affordable = max(0.0, min((budget - exchange.min_cost) / price,
                                      budget / (price * (1 + exchange.open_cost))))
            amount = exchange.round_amount_by_trade_unit(affordable, factor)
        if not np.isfinite(amount) or amount <= 0:
            log['blocked_reason'] = '目标预算不足一手或价格无效，保留目标'
            return TradeDecisionWO([], self)
        order = Order(stock_id=self.stock, amount=amount, start_time=start, end_time=end, direction=direction)
        order.reason = f'RSI目标来自{self._intent_date.date()}；当前前收盘RSI={log["rsi"]}；' + ('超卖线上穿买入目标' if direction == Order.BUY else '规则退出/取消买入目标')
        return TradeDecisionWO([order] if exchange.check_order(order) else [], self)


class DualMAStrategy(RSIStrategy):
    """Compatibility entry point for the existing Qlib code-strategy workbench."""
    pass
