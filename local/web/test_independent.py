import unittest,tempfile,json
from pathlib import Path
from unittest.mock import patch
import independent

CODE='from qlib.strategy.base import BaseStrategy\nclass DualMAStrategy(BaseStrategy):\n    pass\n'
class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)/'qlib'/'local';self.root.mkdir(parents=True)
        self.patch=patch.multiple(independent,ROOT=self.root,LIB=self.root/'user_strategies');self.patch.start()
        (self.root/'strategies').mkdir();(self.root/'strategies/dual_ma.py').write_text(CODE)
        data=self.root/'data/demo/calendars';data.mkdir(parents=True);(data/'day.txt').write_text('2017-01-01\n2018-12-31\n')
    def tearDown(self):self.patch.stop();self.tmp.cleanup()
    def test_save_revisions_and_archive(self):
        first=independent.save_strategy({'name':'test','code':CODE})
        second=independent.save_strategy({'id':first['id'],'name':'changed','code':CODE+'\n# changed'})
        self.assertEqual(len(list((self.root/'user_strategies/revisions').glob('*.py'))),1)
        self.assertNotEqual(first['sha256'],second['sha256'])
        independent.archive_strategy(first['id'])
        self.assertNotIn(first['id'],[s['id'] for s in independent.strategies()])
        self.assertTrue((self.root/'user_strategies'/(first['id']+'.py')).exists())
    def test_invalid_code_and_path(self):
        with self.assertRaises(ValueError):independent.save_strategy({'name':'x','code':'pass'})
        with self.assertRaises(ValueError):independent.save_strategy({'id':'../bad','name':'x','code':CODE})
    def test_rsi_is_standalone_not_a_classic_template(self):
        source=self.root/'strategies/rsi_wilder.py'
        source.write_text(CODE)
        self.assertNotIn('rsi_wilder',[s['id'] for s in independent.strategies()])
        with self.assertRaises(ValueError):independent.classic_template('rsi_wilder')
        with self.assertRaises(ValueError):independent.normalize({'strategy_branch':'classic','strategy_id':'rsi_wilder'})
        self.assertTrue(source.exists())
    def test_settings_validation(self):
        data={'code':CODE,'provider':'data/demo','start':'2018-01-01','end':'2018-03-30'}
        self.assertEqual(independent.normalize(data)['short_window'],5)
        with self.assertRaises(ValueError):independent.normalize({**data,'freq':'1min'})
        with self.assertRaises(ValueError):independent.normalize({**data,'risk':2})
        with self.assertRaises(ValueError):independent.normalize({**data,'short_window':20,'long_window':5})
        with self.assertRaises(ValueError):independent.normalize({**data,'end':'2026-01-01'})
    def test_free_code_ignores_classic_fields(self):
        data={'strategy_branch':'free','code':CODE,'provider':'data/demo','start':'2018-01-01','end':'2018-03-30',
              'stock':'invalid','risk':99,'short_window':20,'long_window':5,'deal_price':'invalid','rsi_window':-1}
        result=independent.normalize(data)
        self.assertEqual(result['configuration_mode'],'code')
        from code_strategy import FORM_FIELDS
        for field in FORM_FIELDS:self.assertNotIn(field,result)
        independent.validate_code('from qlib.strategy.base import BaseStrategy\nclass Strategy(BaseStrategy):\n    pass\n')
    def test_bad_metadata_is_isolated_from_healthy_strategies(self):
        saved=independent.save_strategy({'name':'good','code':CODE})
        (self.root/'user_strategies/bad.json').write_text('{')
        self.assertIn(saved['id'],[s['id'] for s in independent.strategies()])
    def test_published_metadata_keeps_code_consistent_during_source_replacement(self):
        saved=independent.save_strategy({'name':'good','code':CODE})
        source=self.root/'user_strategies'/(saved['id']+'.py')
        source.write_text('incomplete source during replacement')
        loaded=next(s for s in independent.strategies() if s['id']==saved['id'])
        self.assertEqual(loaded['code'],CODE)

if __name__=='__main__':unittest.main()
