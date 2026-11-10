"""Actual Qlib execution capture and daily settlement accounting."""
from __future__ import annotations
from pathlib import Path
import json, math
import numpy as np
import pandas as pd
from qlib.backtest.executor import SimulatorExecutor
from qlib.backtest.decision import Order


class SettlementExecutor(SimulatorExecutor):
    """Capture only real executor results, never strategy planning simulations."""
    def __init__(self, *args, **kwargs):
        self.executions = []
        super().__init__(*args, **kwargs)

    def _collect_data(self, trade_decision, level=0):
        executed, extra = super()._collect_data(trade_decision, level)
        for order, value, fee, price in executed:
            factor = float(order.factor) if order.factor is not None else None
            amount = float(order.deal_amount)
            self.executions.append({
                'order_id': f'Q{len(self.executions)+1:06d}',
                'date': pd.Timestamp(order.start_time).strftime('%Y-%m-%d'),
                'time': pd.Timestamp(order.start_time).isoformat(),
                'symbol': order.stock_id, 'side': 'buy' if order.direction == Order.BUY else 'sell',
                'requested_adjusted_qty': float(order.amount), 'adjusted_qty': amount,
                'quantity': amount * factor if factor is not None else None,
                'adjusted_price': float(price) if np.isfinite(price) else None,
                'price': float(price)/factor if factor and np.isfinite(price) else None,
                'factor': factor, 'value': float(value), 'fee': float(fee),
                'cash_change': (-float(value) if order.direction == Order.BUY else float(value))-float(fee),
                'status': ('partial' if amount+1e-8<float(order.amount) else 'filled') if amount > 0 else 'unfilled',
                'reason': getattr(order, 'reason', '策略生成订单；具体规则见本次代码快照'),
                'source': 'qlib_executor',
            })
            receipt=self.executions[-1]
            print(f"[{receipt['date']}] {receipt['symbol']} {('买入' if receipt['side']=='buy' else '卖出')} 成交股数={receipt['quantity']} 成交价={receipt['price']} 金额={value:.2f} 费用={fee:.2f}；{receipt['reason']}",flush=True)
        return executed, extra


def build_settlements(report, positions, executions, signals, initial_cash):
    """Produce one daily statement and a weighted-average-cost realised P&L ledger."""
    inventory = {}; statements=[]; trades=[]; previous_equity=float(initial_cash)
    previous_cash=float(initial_cash); previous_fees=0.; holding_start={}
    dates={pd.Timestamp(k).strftime('%Y-%m-%d'): v for k,v in positions.items()}
    signal_map={str(s['trade_date'])[:10]:s for s in signals if s.get('trade_date')}
    for day_index,(timestamp,row) in enumerate(report.iterrows()):
        day=pd.Timestamp(timestamp).strftime('%Y-%m-%d'); day_trades=[];realized=0.;closed=[]
        for original in executions:
            if original['date'] != day:continue
            trade=dict(original);symbol=trade['symbol'];qty=trade['adjusted_qty']
            if qty>0:
                held,cost=inventory.get(symbol,(0.,0.))
                if trade['side']=='buy':
                    if held<=1e-10:holding_start[symbol]=day_index
                    inventory[symbol]=(held+qty,cost+trade['value']+trade['fee'])
                    trade['realized_pnl']=None
                else:
                    if qty>held+1e-6:raise ValueError('交割单卖出数量超过记录持仓')
                    allocated=cost*qty/held if held else 0.
                    trade['realized_pnl']=trade['value']-trade['fee']-allocated
                    realized+=trade['realized_pnl'];inventory[symbol]=(max(0.,held-qty),max(0.,cost-allocated))
                    if held-qty<=1e-6:
                        trade['holding_days']=day_index-holding_start.pop(symbol,day_index);closed.append(trade['holding_days'])
            else:trade['realized_pnl']=None
            day_trades.append(trade);trades.append(trade)
        cash=float(row['cash']);equity=float(row['account']);market=float(row['value'])
        total_fees=float(row['total_cost']);fee=total_fees-previous_fees
        cash_flow=sum(t['cash_change'] for t in day_trades)
        cash_error=cash-previous_cash-cash_flow
        fee_error=fee-sum(t['fee'] for t in day_trades)
        # These are actual executor data; fail rather than publish invented balancing entries.
        if abs(cash_error)>0.02 or abs(fee_error)>0.02:
            raise ValueError(f'{day} 交割对账失败 cash={cash_error}, fee={fee_error}')
        holdings=[];position=dates.get(day)
        if position is not None:
            for symbol in position.get_stock_list():
                qty=float(position.get_stock_amount(symbol));price=float(position.get_stock_price(symbol))
                cost=inventory.get(symbol,(0.,0.))[1]
                holdings.append({'symbol':symbol,'adjusted_qty':qty,'adjusted_price':price,
                                 'market_value':qty*price,'cost_basis':cost,'unrealized_pnl':qty*price-cost})
        signal=signal_map.get(day);reason='无新交易信号或尚在历史数据预热期。' if signals else '策略未提供当日信号日志，成交以引擎回报为准。'
        if signal:
            if 'cross' in signal:
                cross=int(signal['cross']);reason=('短均线上穿长均线，目标转为持仓。' if cross>0 else '短均线下穿长均线，目标转为空仓。' if cross<0 else '没有新的均线交叉，维持既有目标。')
            else:reason=str(signal.get('reason') or signal.get('signal') or '信号规则见本次策略代码快照。')
            if signal.get('indicator')=='RSI':
                reason=f"RSI={signal.get('rsi')}；信号={signal.get('signal','hold')}，目标={signal.get('target_weight')}。0取消买入/清仓，空目标保持既有意图。"
            if signal.get('signal_date'):reason+=f" 记录的信号日期为{str(signal['signal_date'])[:10]}。"
            if signal.get('execution_frequency'):reason+=f" 本日按{signal['execution_frequency']}撮合，持仓执行T+1限制。"
            if signal.get('blocked_reason'):reason+=' '+signal['blocked_reason']
        filled=[t for t in day_trades if t['adjusted_qty']>0]
        if not filled:reason+=' 当天无实际成交。'
        statements.append({'date':day,'opening_equity':previous_equity,'closing_equity':equity,
            'opening_cash':previous_cash,'closing_cash':cash,'market_value':market,'daily_pnl':equity-previous_equity,
            'daily_return':float(row['return']-row['cost']),'fees':fee,
            'buy_value':sum(t['value'] for t in filled if t['side']=='buy'),
            'sell_value':sum(t['value'] for t in filled if t['side']=='sell'),
            'realized_pnl':realized,'unrealized_pnl':sum(h['unrealized_pnl'] for h in holdings),
            'trades':day_trades,'holdings':holdings,'signal':signal,'explanation':reason,
            'cash_reconciliation_error':cash_error,'fee_reconciliation_error':fee_error,
            'source':'qlib_executor','complete':True})
        previous_equity=equity;previous_cash=cash;previous_fees=total_fees
    return statements,trades


def performance(report, initial_cash, trades=None):
    returns=(report['return']-report['cost']).astype(float)
    net=(1+returns).cumprod();bench=report['bench'].fillna(0.).astype(float)
    bnet=(1+bench).cumprod();n=len(returns)
    def finite(v):return float(v) if np.isfinite(v) else None
    std=returns.std(ddof=1);relative=returns-bench;vol=relative.std(ddof=1)
    variance=bench.var(ddof=1);beta=returns.cov(bench)/variance if variance>0 else np.nan
    sells=[t for t in (trades or []) if t.get('realized_pnl') is not None and t['adjusted_qty']>0]
    wins=[t for t in sells if t['realized_pnl']>0];loss=[t for t in sells if t['realized_pnl']<0]
    downside=np.sqrt(np.mean(np.minimum(returns,0.)**2))
    result={'net_return':finite(net.iloc[-1]-1),'benchmark_return':finite(bnet.iloc[-1]-1),
      'annualized_return':finite(net.iloc[-1]**(252/n)-1),'benchmark_annualized_return':finite(bnet.iloc[-1]**(252/n)-1),
      'excess_return':finite(net.iloc[-1]-bnet.iloc[-1]),'alpha':finite((returns.mean()-beta*bench.mean())*252),
      'beta':finite(beta),'sharpe':finite(returns.mean()/std*np.sqrt(252)) if std>0 else None,
      'sortino':finite(returns.mean()/downside*np.sqrt(252)) if downside>0 else None,
      'information_ratio':finite(relative.mean()/vol*np.sqrt(252)) if vol>0 else None,
      'max_drawdown':finite((net/net.cummax().clip(lower=1)-1).min()),
      'daily_win_rate':finite((returns>0).sum()/n),
      'sell_win_rate':len(wins)/len(sells) if sells else None,'winning_sells':len(wins) if trades is not None else None,
      'losing_sells':len(loss) if trades is not None else None,
      'profit_loss_ratio':sum(t['realized_pnl'] for t in wins)/abs(sum(t['realized_pnl'] for t in loss)) if loss else None,
      'average_holding_days':finite(np.mean([t['holding_days'] for t in sells if 'holding_days' in t])) if any('holding_days' in t for t in sells) else None}
    return result


def narrate_day(day):
    """Explain money movements without confusing today's P&L with realised trade P&L."""
    parts=[]
    if day.get('complete'):
        filled=[t for t in day['trades'] if t['adjusted_qty']>0]
        for t in filled:
            shares=f"{t['quantity']:,.0f}股" if t.get('quantity') is not None else f"{t['adjusted_qty']:,.4f}个复权单位"
            price=f"{t['price']:.4f}元" if t.get('price') is not None else '未记录原始价'
            parts.append(f"实际{'买入' if t['side']=='buy' else '卖出'}{t['symbol']} {shares}，价格{price}，成交金额{t['value']:,.2f}元、费用{t['fee']:,.2f}元，现金{'增加' if t['cash_change']>=0 else '减少'}{abs(t['cash_change']):,.2f}元。")
        if day.get('realized_pnl') is not None and any(t['side']=='sell' for t in filled):
            parts.append(f"本日卖出的已实现盈亏为{day['realized_pnl']:,.2f}元，这是相对历史含费买入成本的结果，不等于账户单日盈亏。")
    parts.append(f"日末现金{day['closing_cash']:,.2f}元，持仓市值{day['market_value']:,.2f}元，总资产{day['closing_equity']:,.2f}元；较日初总资产{'增加' if day['daily_pnl']>=0 else '减少'}{abs(day['daily_pnl']):,.2f}元。")
    return ' '.join(parts)
