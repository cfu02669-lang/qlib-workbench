"""双均线示例：窗口与方向都在代码内修改；单位为所选周期K线根数。"""
import numpy as np
SHORT = 5
LONG = 20
ALLOW_SHORT = True


def on_bar(context, state):
    prices = np.array([b['close'] for b in context['bars']])
    if len(prices) < LONG+1:
        return {'target': None, 'state': state, 'reason': '均线预热不足'}
    previous_short, previous_long = prices[-SHORT-1:-1].mean(), prices[-LONG-1:-1].mean()
    short, long = prices[-SHORT:].mean(), prices[-LONG:].mean()
    target = None
    if previous_short <= previous_long and short > long:
        target = 1.0
    elif previous_short >= previous_long and short < long:
        target = -1.0 if ALLOW_SHORT else 0.0
    return {'target': target, 'state': state, 'reason': '双均线交叉'}
