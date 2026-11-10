import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

from storage import atomic_json, atomic_text, read_object, json_value
from snapshots import load_snapshot
from code_strategy import code_configuration
from settlement import build_settlements


class EngineeringTest(unittest.TestCase):
    def test_native_dates_numpy_and_missing_values_export(self):
        value=json_value({'date':pd.Timestamp('2025-01-02'),'count':np.int64(3),
            'flag':np.bool_(True),'missing':[pd.NaT,pd.NA,np.nan,np.inf]})
        self.assertEqual(value,{'date':'2025-01-02T00:00:00','count':3,'flag':True,'missing':[None]*4})
        json.dumps(value,allow_nan=False)
        with self.assertRaisesRegex(ValueError,r'\$\.bad'):
            json_value({'bad':object()})

    def test_failed_atomic_replace_keeps_previous_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'state.json';atomic_json(path,{'version':1})
            with patch('storage.os.replace',side_effect=OSError('interrupted')):
                with self.assertRaises(OSError):atomic_json(path,{'version':2})
            self.assertEqual(read_object(path),{'version':1})
            self.assertEqual([p.name for p in Path(temp).iterdir()],['state.json'])

    def test_timestamp_signals_survive_settlement_export(self):
        day=pd.Timestamp('2025-01-02')
        report=pd.DataFrame({'cash':[100000.],'account':[100000.],'value':[0.],
            'total_cost':[0.],'return':[0.],'cost':[0.]},index=[day])
        signals=json_value([{'trade_date':day,'signal_date':pd.Timestamp('2024-12-31'),'signal':'hold'}])
        statements,_=build_settlements(report,{},[],signals,100000.)
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'settlements.json';atomic_json(path,statements)
            result=json.loads(path.read_text(encoding='utf-8'))
            self.assertEqual(result[0]['signal']['trade_date'],'2025-01-02T00:00:00')

    def test_legacy_snapshot_migrates_constructor_and_costs(self):
        source='''from qlib.strategy.base import BaseStrategy
class DualMAStrategy(BaseStrategy):
    def __init__(self, stock='SZ000001', short_window=5, long_window=20, risk_degree=.95):
        self.stock,self.windows,self.weight=stock,(short_window,long_window),risk_degree
        super().__init__()
'''
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);atomic_text(root/'strategy.py',source)
            settings={'stock':'SH601857','short_window':7,'long_window':31,'risk':.4,
                'open_cost':.0003,'close_cost':.0012,'min_cost':1.,'deal_price':'close'}
            atomic_json(root/'summary.json',{'stock':'SH601857','settings':settings})
            snapshot=load_snapshot(root,'local:test')
            self.assertTrue(snapshot['migrated'])
            module=SimpleNamespace();exec(snapshot['code'],module.__dict__)
            cls,kwargs,exchange,_=code_configuration(module,{})
            strategy=cls(**kwargs)
            self.assertEqual((strategy.stock,strategy.windows,strategy.weight),('SH601857',(7,31),.4))
            self.assertEqual(exchange['deal_price'],'close')
            self.assertEqual(exchange['min_cost'],1.)
            self.assertEqual((root/'strategy.py').read_text(),source)

    def test_current_code_snapshot_stays_unchanged_and_hash_is_checked(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source='class Strategy: pass\n';atomic_text(root/'strategy.py',source)
            atomic_json(root/'summary.json',{'settings':{'configuration_mode':'code'}})
            self.assertEqual(load_snapshot(root)['code'],source)
            atomic_json(root/'summary.json',{'code_sha256':'wrong','settings':{}})
            with self.assertRaisesRegex(ValueError,'哈希'):load_snapshot(root)

    def test_rsi_snapshot_retains_history_seed_and_thresholds(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);atomic_text(root/'strategy.py','class DualMAStrategy: pass\n')
            atomic_json(root/'summary.json',{'strategy_kind':'rsi','settings':{
                'stock':'SH601857','risk':1.,'rsi_window':21,'rsi_history_start':'2017-01-01',
                'rsi_oversold':25.,'rsi_overbought':75.,'rsi_exit_rule':'midline'}})
            kwargs=load_snapshot(root)['configuration']['strategy_kwargs']
            self.assertEqual((kwargs['window'],kwargs['history_start'],kwargs['max_weight']),(21,'2017-01-01',1.))
            self.assertEqual(kwargs['exit_rule'],'midline')


if __name__=='__main__':unittest.main()
