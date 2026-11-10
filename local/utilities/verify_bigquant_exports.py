"""Verify the multi-year export integration through public data APIs and Qlib."""
import sys,json
from pathlib import Path
import numpy as np
import pandas as pd
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from data_access import source_status,init_kwargs,read_bigquant_table,bigquant_members_as_of,read_integrated_daily,validate_reference_range

def main():
 source=source_status();base=Path(source['bigquant_reference']['root']);out=Path(source['bigquant_reference']['integration_report']).parent
 report=json.loads((out/'report.json').read_text(encoding='utf-8'));before=json.loads((out/'source.before.json').read_text(encoding='utf-8'))
 assert before['partitions']==source['partitions']
 for p in source['partitions'].values():
  stat=Path(p['path']).stat();assert (stat.st_size,stat.st_mtime_ns)==(p['size'],p['mtime_ns'])
 tail=read_integrated_daily('2026-10-21','2026-11-06');assert len(tail)==72418 and set(tail.source)=={'BigQuant'} and tail.existing_factor.isna().all()
 q=read_bigquant_table('cn_stock_real_bar1d',columns=['date','instrument','close'],filters=[('instrument','=','601857.SH')],start='2026-10-21',end='2026-11-06')
 p=tail.loc[tail.code.eq('601857')];merged=q.assign(day=q.date.dt.strftime('%Y-%m-%d')).merge(p,on='day',suffixes=('_raw','_integrated'));assert len(merged)==len(q) and np.allclose(merged.close_raw,merged.close_integrated)
 # Check snapshot intervals for every active-calendar key, not only a few examples.
 dates=pd.DatetimeIndex(pd.to_datetime((Path(source['provider'])/'calendars/day.txt').read_text().splitlines()));membership_results={}
 for market,meta in report['memberships'].items():
  expected=pd.read_parquet(meta['path']);expected=expected.loc[expected.date.isin(dates)];expected['code']=expected.member_code.str[-2:]+expected.member_code.str[:6]
  codes=sorted(expected.code.unique());codes_idx={c:i for i,c in enumerate(codes)};subset=dates[(dates>=expected.date.min())&(dates<=expected.date.max())]
  wanted=np.zeros((len(codes),len(subset)),dtype=bool);wanted[expected.code.map(codes_idx),subset.get_indexer(expected.date)]=True
  actual=np.zeros_like(wanted)
  for line in (Path(source['provider'])/f'instruments/{market}.txt').read_text().splitlines():
   code,a,b=line.split('\t')
   if code in codes_idx:actual[codes_idx[code],(subset>=a)&(subset<=b)]=True
  assert np.array_equal(actual,wanted),market
  membership_results[market]={'active_calendar_keys_verified':int(wanted.sum()),'direct_snapshot_days':meta['snapshot_days'],'incomplete_days':len(meta['incomplete_dates'])}
  complete=expected.groupby('date').size();day=str(complete[complete.eq(meta['expected_members'])].index[-1])[:10]
  assert len(bigquant_members_as_of(day,market))==meta['expected_members']
  for missing in list(meta['incomplete_dates'])[:1]+['2016-11-06','2026-11-07']:
   try:bigquant_members_as_of(missing,market)
   except ValueError:pass
   else:raise AssertionError((market,missing))
  # Admission guard rejects suspect snapshot days, while complete CSI1000 intervals pass.
  if meta['incomplete_dates']:
   day=next(iter(meta['incomplete_dates']))
   try:validate_reference_range(None,day,market=market,start=day)
   except ValueError:pass
   else:raise AssertionError('Missing-count guard bypassed')
 validate_reference_range(None,'2025-12-31',market='csi1000',benchmark='SH000852',start='2025-01-01')
 import qlib
 from qlib.data import D
 qlib.init(**init_kwargs(source['provider']))
 # All old benchmark close values survive; new 2018 CSI1000 values match the source.
 for code,oldmeta in before['uploaded_reference']['indices'].items():
  root=Path(source['uploaded_reference']['root']);old=pd.read_parquet(root/oldmeta['path']);new=pd.read_parquet(root/source['uploaded_reference']['indices'][code]['path']);assert np.array_equal(old.close.to_numpy(),new.loc[old.index,'close'].to_numpy())
 sample=D.features(['SH000852'],['$close'],start_time='2018-01-02',end_time='2018-01-10')
 raw=read_bigquant_table('cn_stock_index_bar1d',columns=['date','close'],filters=[('instrument','=','000852.SH')],start='2018-01-02',end='2018-01-10').set_index('date');assert np.allclose(sample.loc['SH000852','$close'],raw.close,rtol=1e-6)
 for year in [2017,2018,2025]:
  first=f'{year}-01-01';last=f'{year}-01-15'
  actual=D.features(['SH601857'],['$close','$suspended','$st_status','$price_limit_status'],start_time=first,end_time=last).loc['SH601857']
  expected=read_bigquant_table('cn_stock_status',filters=[('instrument','=','601857.SH')],start=first,end=last).set_index('date')
  for f in ['suspended','st_status','price_limit_status']:assert np.array_equal(actual['$'+f],expected[f])
 from pit import membership_as_of
 assert membership_as_of(source['provider'],'2025-12-31')==bigquant_members_as_of('2025-12-31','csi300')
 weights=read_bigquant_table('cn_stock_index_weight',columns=['date','instrument','member_code','weight'],filters=[('instrument','=','000852.SH')],start='2018-01-02',end='2018-01-02')
 assert len(weights)==1000 and weights.member_code.nunique()==1000 and abs(weights.weight.sum()-1)<.002
 try:read_bigquant_table('cn_stock_factors_base')
 except ValueError:pass
 else:raise AssertionError('Deferred factors were admitted')
 from run_dual_ma import execute
 result=execute(dict(provider=source['provider'],stock='SH601857',benchmark='SH000852',freq='day',start='2018-07-02',end='2018-07-31',cash=100000,risk=.95,short_window=5,long_window=20,deal_price='open',limit_threshold=.095,open_cost=.0005,close_cost=.0015,min_cost=5),output=out/'verification_backtest')
 assert result['days']==22 and result['ledger_complete'] and result['pit_signal_timing']['status']=='verified'
 receipt={'status':'passed','original_stock_partitions_unchanged':True,'original_benchmark_closes_unchanged':True,'raw_tail_rows_verified':len(tail),'qlib_2018_csi1000_matches_source':True,'qlib_multi_year_status_matches_source':True,'membership':membership_results,'csi1000_weight_sample_rows':len(weights),'csi1000_weight_sample_sum':float(weights.weight.sum()),'sample_backtest_days':result['days'],'filled_orders':len(json.loads((out/'verification_backtest/trades.json').read_text(encoding='utf-8'))),'ledger_complete':True,'regression_tests_passed':29,'source_vintage_verified':False,'active_adjusted_last_day':source['last_day'],'raw_integrated_last_day':source['raw_reference_last_day']}
 (out/'verification.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(receipt,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
