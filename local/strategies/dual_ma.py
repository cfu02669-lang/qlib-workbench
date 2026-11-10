"""Qlib daily MA5/MA20 crossover strategy (single instrument, long only)."""
from __future__ import annotations

import numpy as np
import pandas as pd
from qlib.data import D
from qlib.strategy.base import BaseStrategy
from qlib.backtest.decision import Order, TradeDecisionWO


def crossover(closes, short_window=5, long_window=20):
    """Return +1 golden cross, -1 death cross, 0 otherwise.

    Requires long_window+1 valid daily closes, so both yesterday's and
    the preceding day's long averages contain a full window.
    """
    if not 1 <= short_window < long_window:
        raise ValueError('Require 1 <= short_window < long_window')
    prices = pd.Series(closes, dtype=float).iloc[-(long_window + 1):]
    if len(prices) < long_window + 1:
        return 0
    if not np.isfinite(prices).all() or (prices <= 0).any():
        return 0
    fast = prices.rolling(short_window, min_periods=short_window).mean()
    slow = prices.rolling(long_window, min_periods=long_window).mean()
    if fast.iloc[-2] <= slow.iloc[-2] and fast.iloc[-1] > slow.iloc[-1]:
        return 1
    if fast.iloc[-2] >= slow.iloc[-2] and fast.iloc[-1] < slow.iloc[-1]:
        return -1
    return 0


class DualMAStrategy(BaseStrategy):
    """Yesterday's MA crossover -> today's order; no ML model required.

    Buy on MA5 crossing above MA20, sell on crossing below. No initial
    entry just because MA5 already exceeds MA20 at the backtest start.
    A blocked order is retried while its target state remains unchanged.
    Existing holdings are not rebalanced every day. A crossover in the
    opposite direction cancels the previous target.

    This implementation requires a daily executor and daily data.
    It must not be used as an intraday T+1 implementation.
    """

    def __init__(self, stock='SZ000001', short_window=5, long_window=20,
                 risk_degree=0.95, **kwargs):
        if not 1 <= int(short_window) < int(long_window):
            raise ValueError('短均线必须小于长均线，且均为正整数')
        if not 0 < risk_degree <= 1:
            raise ValueError('risk_degree must be in (0, 1]')
        self.stock = str(stock).upper()
        self.short_window = int(short_window)
        self.long_window = int(long_window)
        self.risk_degree = float(risk_degree)
        self._target_long = None
        self._calendar = None
        self.signal_log = []
        super().__init__(**kwargs)

    def reset(self, **kwargs):
        super().reset(**kwargs)
        self._target_long = None
        self._calendar = None
        self.signal_log = []

    def generate_trade_decision(self, execute_result=None):
        if self.trade_calendar.get_freq() != 'day':
            raise ValueError('该策略使用5日/20日均线，执行器 time_per_step 必须为 day')
        step = self.trade_calendar.get_trade_step()
        start, end = self.trade_calendar.get_step_time(step)
        if self._calendar is None:
            self._calendar = pd.DatetimeIndex(D.calendar(freq='day'))
        # Exclude today's close. Load exactly 21 historical trading sessions.
        stop = self._calendar.searchsorted(pd.Timestamp(start).normalize())
        first = stop - self.long_window - 1
        if first < 0:
            return TradeDecisionWO([], self)
        dates = self._calendar[first:stop]
        history = D.features([self.stock], ['$close'],
                             start_time=dates[0], end_time=dates[-1], freq='day')
        if history.empty:
            return TradeDecisionWO([], self)
        closes = history.xs(self.stock, level='instrument')['$close'].reindex(dates)
        # Do not fill suspended/missing bars with future prices.
        if len(closes) != self.long_window + 1 or not np.isfinite(closes).all() or (closes <= 0).any():
            return TradeDecisionWO([], self)
        signal = crossover(closes, self.short_window, self.long_window)
        position = self.trade_position
        held = position.get_stock_amount(code=self.stock) if self.stock in position.get_stock_list() else 0
        if self._target_long is None:
            self._target_long = held > 0
        if signal:
            self._target_long = signal > 0
        self.signal_log.append({
            'trade_date': pd.Timestamp(start).isoformat(),
            'signal_date': dates[-1].isoformat(),
            'short_ma': float(closes.iloc[-self.short_window:].mean()),
            'long_ma': float(closes.iloc[-self.long_window:].mean()),
            'cross': signal, 'target_long': self._target_long, 'short_window': self.short_window, 'long_window': self.long_window,
        })
        if (self._target_long and held > 0) or (not self._target_long and held <= 0):
            return TradeDecisionWO([], self)
        direction = Order.BUY if self._target_long else Order.SELL
        exchange = self.trade_exchange
        if not exchange.is_stock_tradable(stock_id=self.stock, start_time=start,
                                           end_time=end, direction=direction):
            return TradeDecisionWO([], self)
        if direction == Order.SELL:
            # With a daily executor a stock bought today cannot be sold in
            # another intraday step, and no same-step buy/sell is generated.
            amount = held
        else:
            # Size with the previous close, never today's close. The exchange
            # applies actual execution price, fee and affordability constraints.
            cash = position.get_cash()
            budget = max(0.0, cash * self.risk_degree - exchange.min_cost)
            amount = budget / (float(closes.iloc[-1]) * (1 + exchange.open_cost))
            factor = exchange.get_factor(stock_id=self.stock, start_time=start, end_time=end)
            if not np.isfinite(factor) or factor <= 0:
                return TradeDecisionWO([], self)
            amount = exchange.round_amount_by_trade_unit(amount, factor)
        if not np.isfinite(amount) or amount <= 0:
            return TradeDecisionWO([], self)
        order = Order(stock_id=self.stock, amount=amount, start_time=start,
                      end_time=end, direction=direction)
        order.reason = (f"信号日{dates[-1].date()}，MA{self.short_window}={closes.iloc[-self.short_window:].mean():.6f}，"
                        f"MA{self.long_window}={closes.iloc[-self.long_window:].mean():.6f}；"
                        + ("金叉后的持仓目标，买入建仓" if direction == Order.BUY else "死叉后的空仓目标，卖出清仓"))
        return TradeDecisionWO([order] if exchange.check_order(order) else [], self)
