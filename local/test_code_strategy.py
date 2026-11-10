"""Verify code owns constructor parameters and execution configuration."""
import unittest
from types import SimpleNamespace
from qlib.strategy.base import BaseStrategy
from code_strategy import code_configuration, strategy_codes


class Strategy(BaseStrategy):
    def __init__(self, symbol='SH601857', window=9, weight=1.):
        self.stock, self.window, self.weight = symbol, window, weight
        super().__init__()


class CodeStrategyTest(unittest.TestCase):
    def test_constructor_defaults_are_not_overridden_by_form(self):
        settings=dict(stock='SZ000001',short_window=5,long_window=20,risk=.95)
        cls,kwargs,exchange,codes=code_configuration(SimpleNamespace(Strategy=Strategy),settings)
        strategy=cls(**kwargs)
        self.assertEqual(kwargs,{})
        self.assertEqual((strategy.stock,strategy.window,strategy.weight),('SH601857',9,1.))
        self.assertEqual(strategy_codes(strategy,codes),['SH601857'])

    def test_explicit_code_configuration_and_pool(self):
        module=SimpleNamespace(Strategy=Strategy,BACKTEST_CONFIG={
            'strategy_kwargs':{'symbol':'SZ000002','window':17,'weight':.4},
            'exchange_kwargs':{'open_cost':.0003,'min_cost':1.},
            'codes':['SZ000002','SH601857'],
        })
        cls,kwargs,exchange,codes=code_configuration(module,{})
        strategy=cls(**kwargs)
        self.assertEqual((strategy.stock,strategy.window,strategy.weight),('SZ000002',17,.4))
        self.assertEqual(exchange['open_cost'],.0003)
        self.assertEqual(exchange['min_cost'],1.)
        self.assertEqual(strategy_codes(strategy,codes),['SZ000002','SH601857'])

    def test_research_context_does_not_override_indicator_parameters(self):
        class ContextStrategy(Strategy):
            ACCEPTS_RESEARCH_CONTEXT=True
        cls,kwargs,_,_=code_configuration(SimpleNamespace(DualMAStrategy=ContextStrategy),{'start':'2025-01-01','end':'2025-12-31'})
        self.assertEqual(kwargs,{'research_start':'2025-01-01','research_end':'2025-12-31'})

    def test_bad_configuration_is_rejected(self):
        for config in ([],{'exchange_kwargs':{'open_cost':float('nan')}},
                       {'exchange_kwargs':{'open_cost':-.1}}, {'strategy_kwargs':[]}, {'unknown':1}):
            with self.assertRaises(ValueError):
                code_configuration(SimpleNamespace(Strategy=Strategy,BACKTEST_CONFIG=config),{})
        with self.assertRaises(ValueError):strategy_codes(SimpleNamespace(),None)
        with self.assertRaises(ValueError):strategy_codes(SimpleNamespace(stock='SH601857'),['SZ000001'])


if __name__=='__main__':unittest.main()
