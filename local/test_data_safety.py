"""Data admission regression checks: content integrity, quarantine and historical projections."""
from pathlib import Path
from unittest.mock import patch
import tempfile,unittest,json,os
import pandas as pd
import data_safety as safety
import data_access as access
from storage import atomic_json


class DataSafetyTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.patch=patch.object(safety,'ROOT',self.root);self.patch.start()
        self.provider=self.root/'data/provider';self.ref=self.root/'data/reference';self.provider.mkdir(parents=True);self.ref.mkdir()
        self.tables={};self.files={}
        def table(name,data):
            frame=pd.DataFrame(data);path=self.ref/(name+'.parquet');frame.to_parquet(path,index=False)
            file=safety._file(path);self.files[str(path)]=file
            self.tables[name]={'columns':list(frame),'verification':'all_partition_hashes_and_row_counts_verified',
                'parts':[{**file,'rows':len(frame),'actual_first':'2018-01-02' if 'date' in frame else None,'actual_last':'2018-01-04' if 'date' in frame else None}]}
        self.day=pd.Timestamp('2018-01-02')
        table('cn_stock_real_bar1d',{'date':[self.day],'instrument':['600000.SH'],'open':[10.],'high':[11.],'low':[9.],
            'close':[10.],'volume':[100.],'amount':[1000.],'adjust_factor':[2.]})
        table('cn_stock_bar1d',{'date':[self.day],'instrument':['600000.SH'],'close':[30.]})
        table('cn_stock_basic_info',{'instrument':['600000.SH'],'list_date':[pd.Timestamp('2017-01-01')],
            'delist_date':[pd.Timestamp('2026-01-01')],'industry':['future-industry'],'name':['future-name']})
        table('cn_stock_st',{'instrument':['600000.SH'],'special_treatment':['*ST:20200101']})
        table('cn_stock_status',{'date':[self.day],'instrument':['600000.SH'],'st_status':[0],'is_risk_warning':[0],
            'suspended':[0],'price_limit_status':[2],'exdr':[0]})
        (self.provider/'calendars').mkdir();(self.provider/'instruments').mkdir()
        (self.provider/'calendars/day.txt').write_text('2018-01-02\n2018-01-03\n2018-01-04\n')
        (self.provider/'instruments/all.txt').write_text('SH600000\t2018-01-02\t2018-01-04\n')
        snapshot=self.ref/'members.parquet'
        pd.DataFrame({'date':[self.day,pd.Timestamp('2018-01-03'),pd.Timestamp('2018-01-03'),pd.Timestamp('2018-01-04'),pd.Timestamp('2018-01-04')],
            'member_code':['600000.SH','600000.SH','600001.SH','600000.SH','600001.SH']}).to_parquet(snapshot,index=False)
        self.source={'status':'ready','database_id':'bigquant','feature_provider':{'class':'DailyFeatureProvider','module_path':'daily_source'},
            'bigquant_reference':{'root':str(self.ref),'manifest':'manifest.json','release':'fixture','memberships':{
                'csi300':{'path':str(snapshot),'first_day':'2018-01-02','last_day':'2018-01-04','expected_members':2,'incomplete_dates':{}}}}}
        atomic_json(self.provider/'source.json',self.source);atomic_json(self.ref/'manifest.json',{'tables':self.tables})
        for path in [self.provider/'source.json',self.provider/'calendars/day.txt',self.provider/'instruments/all.txt',self.ref/'manifest.json',snapshot]:self.files[str(path)]=safety._file(path)
        base=safety._base();release=base/'releases/fixture';release.mkdir(parents=True)
        pd.DataFrame({'date':[self.day],'instrument':['600000.SH']}).to_parquet(release/'adjusted_quarantine.parquet',index=False)
        registry={'policy_version':safety.POLICY_VERSION,'source_release':'fixture','files':self.files,'canonical_price_policy':'raw*factor',
            'quarantine':{'rows':1,'file':'adjusted_quarantine.parquet'},'artifacts':{'adjusted_quarantine.parquet':safety._file(release/'adjusted_quarantine.parquet')}}
        atomic_json(release/'registry.json',registry);atomic_json(base/'current.json',{'registry':'releases/fixture/registry.json','sha256':safety._sha(release/'registry.json')})

    def tearDown(self):
        self.patch.stop();self.temp.cleanup()

    def test_zero_change_time_does_not_skip_second_deep_check(self):
        path = self.ref/'cn_stock_real_bar1d.parquet'
        with patch.object(safety, '_change_token', return_value=0):
            safety.validate_safety_registry(self.provider, deep=True)
            changed = bytearray(path.read_bytes())
            changed[len(changed)//2] ^= 1
            path.write_bytes(changed)
            os.utime(path, ns=(path.stat().st_atime_ns, self.files[str(path)]['mtime_ns']))
            with self.assertRaisesRegex(ValueError, 'SHA256'):
                safety.validate_safety_registry(self.provider, deep=True)

    def test_same_size_restored_mtime_content_tamper_is_detected(self):
        path=self.ref/'cn_stock_real_bar1d.parquet';record=self.files[str(path)]
        safety.verify_file(record)
        original=path.read_bytes();changed=bytearray(original);changed[len(changed)//2]^=1
        path.write_bytes(changed);os.utime(path,ns=(path.stat().st_atime_ns,record['mtime_ns']))
        with self.assertRaisesRegex(ValueError,'SHA256'):safety.verify_file(record)

    def test_quarantined_source_cannot_enter_research_even_narrow_projection(self):
        with self.assertRaisesRegex(ValueError,'隔离'):
            access.read_bigquant_table('cn_stock_bar1d',columns=['close'],provider=self.provider)
        raw=access.read_bigquant_table('cn_stock_bar1d',columns=['close'],provider=self.provider,raw_audit=True)
        self.assertEqual(float(raw.close.iloc[0]),30.);self.assertFalse(raw.attrs['research_allowed'])

    def test_canonical_adjustment_uses_same_row_factor_once(self):
        result=access.read_bigquant_adjusted_daily('2018-01-02','2018-01-02',instruments=['SH600000'],provider=self.provider)
        self.assertEqual(float(result.close.iloc[0]),20.);self.assertEqual(float(result.volume.iloc[0]),50.)
        self.assertEqual(float(result.vwap.iloc[0]),20.);self.assertFalse(result.attrs['formal_pit_certified'])

    def test_static_future_snapshot_fields_are_blocked(self):
        with self.assertRaisesRegex(ValueError,'事后'):
            access.read_bigquant_table('cn_stock_basic_info',provider=self.provider)
        with self.assertRaisesRegex(ValueError,'禁止回填'):
            access.read_bigquant_as_of('cn_stock_basic_info','2018-01-02',columns=['instrument','delist_date'],provider=self.provider)
        projected=access.read_bigquant_as_of('cn_stock_basic_info','2018-01-02',provider=self.provider)
        self.assertEqual(list(projected),['instrument','list_date']);self.assertEqual(len(projected),1)
        self.assertFalse(projected.attrs['source_vintage_verified'])

    def test_st_asof_reads_dated_observation_not_future_event_string(self):
        result=access.read_bigquant_as_of('cn_stock_st','2018-01-02',provider=self.provider)
        self.assertEqual(int(result.st_status.iloc[0]),0);self.assertNotIn('special_treatment',result)
        before_close=access.read_bigquant_as_of('cn_stock_st','2018-01-02 10:00:00',provider=self.provider)
        self.assertTrue(before_close.empty)

    def test_train_snapshot_defect_is_not_hidden_by_good_test(self):
        safety.validate_reference_segments(self.provider,{'test':['2018-01-04','2018-01-04']},'csi300')
        with self.assertRaisesRegex(ValueError,'train区间'):
            safety.validate_reference_segments(self.provider,{'train':['2018-01-02','2018-01-02'],'test':['2018-01-04','2018-01-04']},'csi300')

    def test_old_storage_code_is_rejected_instead_of_silent_empty(self):
        for value in ['000022','SZ000022','000022.SZ']:
            with self.assertRaisesRegex(ValueError,'静默联接'):safety.reject_retired_alias(value)
        safety.reject_retired_alias('SZ001872')

    def test_code_alias_switches_only_at_effective_date(self):
        self.assertEqual(safety.resolve_symbol_as_of('SZ001872','2018-12-25')['historical'],'SZ000022')
        self.assertEqual(safety.resolve_symbol_as_of('000022.SZ','2018-12-26')['historical'],'SZ001872')
        self.assertEqual(safety.resolve_symbol_as_of('601313.SH','2017-01-01')['canonical'],'SH601360')


if __name__=='__main__':unittest.main()
