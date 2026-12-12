"""AI自适应网格：滚动岭回归预测 + 波动率格距 + 分档仓位。
用于币安自由代码入口；target是最大名义敞口的比例，None维持、0清仓。
K线触发市价调仓，不是预挂限价单；不保证盈利。
"""
import numpy as np

TRAIN_WINDOW = 160
MIN_TRAIN = 64
RIDGE = 10.0
GRID_LEVELS = 5
MIN_SPACING = 0.003
VOL_SPACING = 0.8
MAX_DRAWDOWN = 0.10
MAX_BAR_VOL = 0.03
ALLOW_SHORT = True


def on_bar(context, state):
    close = np.array([b['close'] for b in context['bars']])
    equity = float(context['equity'])
    state = dict(state)
    state['peak_equity'] = max(float(state.get('peak_equity', equity)), equity)
    drawdown = equity / max(state['peak_equity'], 1e-12) - 1
    if drawdown <= -MAX_DRAWDOWN or equity <= 0:
        state['halted'] = True
    if state.get('halted'):
        return {'target': 0.0, 'state': state, 'reason': '回撤停机；需新建会话重新启用', 'metrics': {'drawdown': drawdown}}
    if len(close) < MIN_TRAIN + 34:
        return {'target': None, 'state': state, 'reason': '模型预热不足，至少需要98根完整K线'}
    returns = np.diff(np.log(close))

    def features(i):
        return [returns[i-1], np.log(close[i]/close[i-4]), np.log(close[i]/close[i-16]),
                float(np.std(returns[i-16:i])), close[i]/float(np.mean(close[i-31:i+1]))-1]

    # 最晚训练标签为当前已完成K线收益，不读取下一根K线。
    indices = list(range(max(32, len(close)-TRAIN_WINDOW-1), len(close)-1))
    x = np.array([features(i) for i in indices])
    y = np.array([np.log(close[i+1]/close[i]) for i in indices])
    mean, scale = x.mean(axis=0), np.maximum(x.std(axis=0), 1e-8)
    z = (x-mean)/scale
    beta = np.linalg.solve(z.T@z+RIDGE*np.eye(z.shape[1]), z.T@(y-y.mean()))
    prediction = float(y.mean()+((np.array(features(len(close)-1))-mean)/scale)@beta)
    vol = max(float(np.std(returns[-32:])), 1e-6)
    prediction = float(np.clip(prediction, -2*vol, 2*vol))
    center = float(np.mean(close[-32:])*np.exp(3*prediction))
    cost_floor = 2*float(context.get('fee_rate', 0.0005))+2*float(context.get('slippage_bps', 2))/10000
    spacing = max(MIN_SPACING, VOL_SPACING*vol, cost_floor*1.5)
    level = int(np.clip(np.rint(np.log(center/close[-1])/spacing), -GRID_LEVELS, GRID_LEVELS))
    target = level/GRID_LEVELS
    trend = abs(float(np.log(close[-1]/close[-17])))
    risk_off = vol > MAX_BAR_VOL or trend > 3*vol*np.sqrt(16)
    if risk_off:
        target = 0.0
    if not ALLOW_SHORT:
        target = max(0.0, target)
    previous = state.get('last_target')
    emitted = target if previous is None or target != previous else None
    state['last_target'] = target
    return {'target': emitted, 'state': state, 'reason': '趋势/波动风险退出' if risk_off else 'AI中轴网格调仓',
            'metrics': {'prediction': prediction, 'volatility': vol, 'center': center, 'spacing': spacing,
                        'grid_level': level, 'target': target, 'drawdown': drawdown, 'train_samples': len(y)}}
