import copy,json,tempfile,unittest
from pathlib import Path
import pandas as pd
from ml_cache import load_or_build

class DatasetFixture:
    def __init__(self):self.values=pd.DataFrame({('feature','x'):[1.,2.],('label','y'):[.1,.2]})
    def config(self,**kwargs):pass
    def prepare(self,*args,**kwargs):return self.values

class CacheTests(unittest.TestCase):
    def fixture(self,root):
        p=root/'provider';(p/'calendars').mkdir(parents=True);(p/'instruments').mkdir()
        (p/'calendars/day.txt').write_text('2018-01-02\n');(p/'instruments/all.txt').write_text('SH600000 2018-01-02 2021-01-01')
        raw=p/'raw';raw.write_bytes(b'abcd')
        (p/'source.json').write_text(json.dumps({'feature_provider':{'class':'DailyFeatureProvider'},'partitions':{'2018':{'path':str(raw)}}}))
        return {'qlib_init':{'provider_uri':str(p)},'task':{'dataset':{'kwargs':{'handler':{'kwargs':{'fit_start_time':'2018-01-01','fit_end_time':'2019-12-27','infer_processors':[]}},'segments':{'train':['2018','2019'],'valid':['2020','2020'],'test':['2021','2021']}}}}}
    def test_reuse_model_independently_and_invalidate_source_and_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            r=Path(tmp);cfg=self.fixture(r);calls=[]
            def build():calls.append(1);return DatasetFixture()
            _,a=load_or_build(cfg,build,lambda *x:None,r/'cache');self.assertFalse(a['hit'])
            other=copy.deepcopy(cfg);other['ml_parameters']={'alpha':100}
            _,b=load_or_build(other,build,lambda *x:None,r/'cache');self.assertTrue(b['hit']);self.assertEqual(len(calls),1)
            (r/'provider/raw').write_bytes(b'efgh')
            _,c=load_or_build(cfg,build,lambda *x:None,r/'cache');self.assertFalse(c['hit']);self.assertNotEqual(a['key'],c['key'])
            cfg['task']['dataset']['kwargs']['handler']['kwargs']['fit_end_time']='2018-12-31'
            _,d=load_or_build(cfg,build,lambda *x:None,r/'cache');self.assertFalse(d['hit'])
    def test_corrupt_payload_is_rebuilt_and_cancelled_build_never_published(self):
        with tempfile.TemporaryDirectory() as tmp:
            r=Path(tmp);cfg=self.fixture(r)
            _,a=load_or_build(cfg,DatasetFixture,lambda *x:None,r/'cache')
            (r/'cache'/a['key']/'dataset.pkl').write_bytes(b'broken')
            _,b=load_or_build(cfg,DatasetFixture,lambda *x:None,r/'cache');self.assertFalse(b['hit'])
            cfg['task']['dataset']['kwargs']['handler']['kwargs']['fit_end_time']='2018-12-31'
            def cancel():raise KeyboardInterrupt()
            with self.assertRaises(KeyboardInterrupt):load_or_build(cfg,cancel,lambda *x:None,r/'cancelled')
            self.assertFalse(list((r/'cancelled').glob('*/manifest.json')))

if __name__=='__main__':unittest.main()
