"""Previous-session daily MA signals, minute execution, single A-share stock."""
import numpy as np
import pandas as pd
from qlib.data import D
from qlib.backtest.decision import Order, TradeDecisionWO
from strategies.dual_ma import DualMAStrategy as DailyStrategy, crossover

class DualMAStrategy(DailyStrategy):
    SIGNAL_FREQUENCY = 'day'
    EXECUTION_FREQUENCIES = ('1min','5min')

    def reset(self, **kwargs):
        super().reset(**kwargs)
        self._session=None;self._daily_history=None;self._entry_target=None
        self._sellable=0.;self._previous_held=0.;self._signal=None

    def generate_trade_decision(self, execute_result=None):
        freq=self.trade_calendar.get_freq()
        if freq not in self.EXECUTION_FREQUENCIES:raise ValueError('此模板使用日均线信号，执行周期须为1min或5min')
        start,end=self.trade_calendar.get_step_time(self.trade_calendar.get_trade_step())
        time=pd.Timestamp(start);day=time.normalize();clock=time.hour*60+time.minute
        position=self.trade_position
        held=position.get_stock_amount(self.stock) if self.stock in position.get_stock_list() else 0.
        if self._session!=day:
            self._session=day;self._sellable=held;self._previous_held=held
            if self._daily_history is None:
                cal=pd.DatetimeIndex(D.calendar(freq='day'))
                first=max(0,cal.searchsorted(day)-self.long_window-1)
                last=pd.Timestamp(self.trade_calendar.end_time).normalize()
                frame=D.features([self.stock],['$close'],start_time=cal[first],end_time=last,freq='day')
                self._daily_history=frame.xs(self.stock,level='instrument')['$close'].reindex(cal[first:cal.searchsorted(last,side='right')])
            history=self._daily_history.loc[self._daily_history.index<day].iloc[-(self.long_window+1):]
            self._signal=None
            if len(history)==self.long_window+1 and np.isfinite(history).all() and (history>0).all():
                cross=crossover(history,self.short_window,self.long_window)
                if self._target_long is None:self._target_long=held>0
                if cross:
                    self._target_long=cross>0;self._entry_target=None
                self._signal={'trade_date':time.isoformat(),'signal_date':history.index[-1].isoformat(),
                    'short_ma':float(history.iloc[-self.short_window:].mean()),'long_ma':float(history.iloc[-self.long_window:].mean()),
                    'cross':cross,'target_long':self._target_long,'short_window':self.short_window,'long_window':self.long_window,
                    'signal_frequency':'day','execution_frequency':freq,'reference_close':float(history.iloc[-1])}
                self.signal_log.append(self._signal)
        else:
            self._sellable=max(0.,self._sellable-max(0.,self._previous_held-held))
            self._previous_held=held
        # Source auction and after-hours records are not continuous-session orders.
        if not ((570<clock<=690) or (780<clock<=900)) or self._signal is None:return TradeDecisionWO([],self)
        exchange=self.trade_exchange;direction=Order.BUY if self._target_long else Order.SELL
        if direction==Order.BUY:
            if self._entry_target is None:
                if held>0:return TradeDecisionWO([],self)
                budget=max(0.,position.get_cash()*self.risk_degree-exchange.min_cost)
                self._entry_target=budget/(self._signal['reference_close']*(1+exchange.open_cost))
            amount=max(0.,self._entry_target-held)
        else:
            amount=min(held,self._sellable)
            if held>0 and amount<=0:self._signal['blocked_reason']='T+1：当日买入股票不能当日卖出'
        if not exchange.is_stock_tradable(self.stock,start,end,direction):return TradeDecisionWO([],self)
        factor=exchange.get_factor(self.stock,start,end)
        if not np.isfinite(factor) or factor<=0:return TradeDecisionWO([],self)
        amount=exchange.round_amount_by_trade_unit(amount,factor)
        if not np.isfinite(amount) or amount<=0:return TradeDecisionWO([],self)
        order=Order(self.stock,amount,direction,start,end)
        order.reason=f"截至{self._signal['signal_date'][:10]}的MA{self.short_window}/MA{self.long_window}日均线信号；{freq}撮合；"+('买入目标持仓' if direction==Order.BUY else '卖出T+1可用持仓')
        return TradeDecisionWO([order] if exchange.check_order(order) else [],self)
