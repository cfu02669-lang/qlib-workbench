"""Verify isolation and real fixed-strategy execution for both subdatabases."""
from pathlib import Path
import sys,json
import numpy as np
import pandas as pd
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT),str(ROOT/'web')]
from subdatabases import databases
from data_access import source_status,init_kwargs,read_integrated_daily,read_bigquant_table
from independent import normalize

def main():
 import qlib
 from qlib.data import D
 from run_dual_ma import execute
 from server import runs,runpath
 items=databases();assert len(items)==2
 out=ROOT/'audits/two_subdatabases_20261108';out.mkdir(parents=True,exist_ok=True)
 code=(ROOT/'strategies/dual_ma.py').read_text(encoding='utf-8-sig');summaries={}
 for item in items:
  p=item['provider'];m=source_status(p);assert m['database_id']==item['id']
  raw=read_integrated_daily('2026-10-21','2026-11-06',codes=['601857'],provider=p)
  if item['id']=='legacy_three':
   assert raw.empty and 'bigquant_reference' not in m and 'downloaded_reference' not in m
   try:read_bigquant_table('cn_stock_status',provider=p)
   except ValueError:pass
   else:raise AssertionError('BigQuant leaked into three-source database')
  else:assert len(raw)>0 and raw.source.eq('BigQuant').all()
  qlib.init(**init_kwargs(p))
  f=D.features(['SH601857'],['$raw_close','$close','$factor','$raw_volume','$volume','$suspended'],start_time='2025-07-01',end_time='2025-07-31').loc['SH601857']
  assert f['$close'].notna().all()
  assert np.allclose(f['$raw_close']*f['$factor'],f['$close'],rtol=1e-6)
  assert np.allclose(f['$volume']*f['$factor'],f['$raw_volume'],rtol=1e-6)
  if item['id']=='legacy_three':assert f['$suspended'].isna().all()
  else:assert f['$suspended'].notna().all()
  settings=normalize(dict(database_id=item['id'],provider=p,code=code,name='双库验收 MA5/MA20',stock='SH601857',start='2025-07-01',end='2025-07-31',cash=100000,risk=.95))
  settings.pop('code');summary=execute(settings);assert summary['database_id']==item['id'] and summary['ledger_complete'] and summary['days']==23
  summaries[item['id']]={'run_id':'local:'+Path(summary['output']).name,'output':summary['output'],'days':summary['days'],'net_return':summary['net_return'],'benchmark_return':summary['performance']['benchmark_return'],'catalog_id':summary['data_catalog_id']}
  wrong={**settings,'database_id':'bigquant' if item['id']=='legacy_three' else 'legacy_three','code':code}
  try:normalize(wrong)
  except ValueError:pass
  else:raise AssertionError('Forged database/provider combination was accepted')
 big=next(i for i in items if i['id']=='bigquant');qlib.init(**init_kwargs(big['provider']))
 recent=D.features(['SH601857','SH000852'],['$close'],start_time='2026-11-02',end_time='2026-11-06');assert len(recent)==10 and recent['$close'].notna().all()
 latest=normalize(dict(database_id='bigquant',provider=big['provider'],code=code,name='BigQuant 最新日期验收',stock='SH601857',start='2026-10-21',end='2026-11-05',cash=100000))
 latest.pop('code');summary=execute(latest,output=out/'latest_bigquant_backtest');assert summary['ledger_complete'] and summary['days']>0
 published=runs()
 for item in items:
  rid=summaries[item['id']]['run_id'];r=next(x for x in published if x['id']==rid);assert r['database_id']==item['id'];assert runpath(rid)==Path(summaries[item['id']]['output'])
 assert any(r.get('database_id')=='historical' for r in published)
 receipt={'status':'passed','legacy_no_bigquant_reads':True,'new_source_uses_own_factor_and_share_volume':True,'forged_provider_database_pairs_rejected':True,'latest_bigquant_stock_and_index_rows':len(recent),'latest_backtest_days':summary['days'],'two_backtests':summaries,'nested_result_lookup':True,'historical_results_retained':True}
 (out/'verification.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(receipt,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
