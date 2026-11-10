"""Configure free-code strategies without injecting classic form parameters."""
import math
import re


FORM_FIELDS = (
    'stock', 'short_window', 'long_window', 'risk', 'strategy_kind',
    'rsi_window', 'rsi_oversold', 'rsi_overbought', 'rsi_exit_rule',
    'rsi_warmup_sessions', 'rsi_history_start', 'volume_participation',
    'deal_price', 'open_cost', 'close_cost', 'min_cost', 'limit_threshold',
)
EXCHANGE_DEFAULTS = dict(
    deal_price='open', open_cost=.0005, close_cost=.0015,
    min_cost=5., limit_threshold=.095,
)


def code_configuration(module, settings):
    """Return the declared class, constructor arguments and execution settings."""
    config = getattr(module, 'BACKTEST_CONFIG', {})
    if not isinstance(config, dict):
        raise ValueError('代码中的 BACKTEST_CONFIG 必须为字典')
    unknown = set(config) - {'strategy_kwargs', 'exchange_kwargs', 'codes'}
    if unknown:
        raise ValueError('未知 BACKTEST_CONFIG 配置：' + ', '.join(sorted(unknown)))
    cls = getattr(module, 'Strategy', None) or getattr(module, 'DualMAStrategy', None)
    from qlib.strategy.base import BaseStrategy
    if not isinstance(cls, type) or not issubclass(cls, BaseStrategy):
        raise ValueError('代码须定义继承 Qlib BaseStrategy 的 Strategy 或 DualMAStrategy 类')
    kwargs = config.get('strategy_kwargs', {})
    if not isinstance(kwargs, dict):
        raise ValueError('strategy_kwargs 必须为字典')
    kwargs = dict(kwargs)
    if getattr(cls, 'ACCEPTS_RESEARCH_CONTEXT', False):
        kwargs.setdefault('research_start', settings['start'])
        kwargs.setdefault('research_end', settings['end'])
    exchange = config.get('exchange_kwargs', {})
    if not isinstance(exchange, dict):
        raise ValueError('exchange_kwargs 必须为字典')
    unknown = set(exchange) - set(EXCHANGE_DEFAULTS)
    if unknown:
        raise ValueError('未知 exchange_kwargs 配置：' + ', '.join(sorted(unknown)))
    exchange = {**EXCHANGE_DEFAULTS, **exchange}
    if exchange['deal_price'] not in ('open', 'close', 'vwap'):
        raise ValueError('deal_price 须为 open、close 或 vwap')
    for key in ('open_cost', 'close_cost', 'min_cost', 'limit_threshold'):
        exchange[key] = float(exchange[key])
        if not math.isfinite(exchange[key]):
            raise ValueError('交易设置必须为有限数值')
    if (not 0 <= exchange['open_cost'] < .2 or not 0 <= exchange['close_cost'] < .2
            or not 0 <= exchange['min_cost'] <= 10000 or not 0 < exchange['limit_threshold'] < 1):
        raise ValueError('代码中的费用或涨跌停阈值无效')
    return cls, kwargs, exchange, config.get('codes')


def strategy_codes(strategy, declared=None):
    """Infer a single-stock class, or use an explicitly declared stock pool."""
    codes = declared
    if codes is None and getattr(strategy, 'stock', None):
        codes = [strategy.stock]
    if not isinstance(codes, (list, tuple)) or not codes:
        raise ValueError('请在 BACKTEST_CONFIG["codes"] 中声明股票池；单股策略也可设置 self.stock')
    result = []
    for code in codes:
        code = str(code).upper()
        if not re.fullmatch(r'(SH|SZ|BJ)[0-9]{6}', code):
            raise ValueError('代码股票池须使用 SH601857、SZ000001 等 Qlib 格式')
        if code not in result:
            result.append(code)
    stock = getattr(strategy, 'stock', None)
    if stock and str(stock).upper() not in result:
        raise ValueError('策略 self.stock 不在 BACKTEST_CONFIG 声明的股票池中')
    return result
