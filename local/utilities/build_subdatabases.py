"""Create two isolated, reproducible Qlib day databases from the source layers."""
from pathlib import Path
from collections import defaultdict
import sys,json,copy,hashlib
import numpy as np
import pandas as pd
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from ingest_bigquant_exports import dump
BASE=ROOT/'data/subdatabases';CAT=json.loads((ROOT/'data/bigquant_reference/manifest.json').read_text(encoding='utf-8'));INTEGRATION=ROOT/'data/bigquant_reference/integration'/CAT['release']
def read(table,columns=None,year=None):
 parts=CAT['tables'][table]['parts'];frames=[]
 for part in parts:
  if not part['rows']:continue
  if year and (part['actual_first'][:4]>year or part['actual_last'][:4]<year):continue
  frames.append(pd.read_parquet(part['path'],columns=columns))
 return pd.concat(frames,ignore_index=True) if frames else pd.DataFrame(columns=columns or CAT['tables'][table]['columns'])
def main():
 BASE.mkdir(parents=True,exist_ok=True)
 original=json.loads((INTEGRATION/'source.before.json').read_text(encoding='utf-8'))
 legacy=BASE/'legacy_three';big=BASE/'bigquant'
 for root in [legacy,big]:
  (root/'calendars').mkdir(parents=True,exist_ok=True);(root/'instruments').mkdir(exist_ok=True)
 old=copy.deepcopy(original)
 for name in ['downloaded_reference','bigquant_reference']:old.pop(name,None)
 old.update(database_id='legacy_three',database_name='三来源整合库',database_sources=['历史原库','CSMAR','CNRDS'])
 old['catalog_id']='legacy-three-'+original['catalog_id'].split('+')[0]
 for relative in ['calendars/day.txt','instruments/all.txt']:(legacy/relative).write_bytes((ROOT/'data/cn_day_history'/relative).read_bytes())
 (legacy/'instruments/csi300.txt').write_bytes((INTEGRATION/'csi300.before.txt').read_bytes())
 raw_manifest=ROOT/'data/uploaded_reference/combined_daily/three_sources/manifest.json'
 dump(raw_manifest,json.loads((INTEGRATION/'combined_daily.before.json').read_text(encoding='utf-8')))
 old['uploaded_reference']['integrated_daily']['path']=str(raw_manifest.relative_to(Path(old['uploaded_reference']['root'])))
 old['raw_reference_last_day']='2026-10-20';old['uploaded_reference']['integrated_daily']['last_day']='2026-10-20'
 dump(legacy/'source.json',old)
 partitions={};spans={};all_days=set();rows=0
 columns=['date','instrument','open','high','low','close','volume','amount','adjust_factor']
 states=['st_status','is_risk_warning','suspended','price_limit_status','exdr']
 for y in range(2016,2027):
  year=str(y);target=big/'partitions'/(year+'.parquet');target.parent.mkdir(exist_ok=True)
  q=read('cn_stock_real_bar1d',columns,year);s=read('cn_stock_status',['date','instrument']+states,year)
  assert not q.duplicated(['date','instrument']).any() and not s.duplicated(['date','instrument']).any()
  q=q.merge(s,on=['date','instrument'],how='outer',validate='one_to_one',indicator=True)
  assert q._merge.eq('both').all()
  assert q.instrument.str.fullmatch(r'\d{6}\.(SH|SZ|BJ)').all()
  assert np.isfinite(q.adjust_factor).all() and q.adjust_factor.gt(0).all()
  q['code']=q.instrument.str[:6];q['day']=pd.to_datetime(q.date).dt.strftime('%Y-%m-%d')
  assert not q.duplicated(['day','code']).any()
  q=q.rename(columns={'adjust_factor':'existing_factor'});q['source']='BigQuant'
  q=q[['code','day','instrument','open','high','low','close','volume','amount','existing_factor','source']+states].sort_values(['code','day'])
  q.to_parquet(target,index=False,compression='zstd');stat=target.stat()
  partitions[year]={'path':str(target),'size':stat.st_size,'mtime_ns':stat.st_mtime_ns,'rows':len(q)}
  rows+=len(q);all_days.update(q.day.unique())
  for code,g in q.groupby('instrument',sort=False):
   name=code[-2:]+code[:6];a,b=g.day.min(),g.day.max()
   if name in spans:a=min(a,spans[name][0]);b=max(b,spans[name][1])
   spans[name]=(a,b)
  print('Built BigQuant year',year,len(q),flush=True)
 dates=sorted(all_days);(big/'calendars/day.txt').write_text('\n'.join(dates)+'\n',encoding='utf-8')
 (big/'instruments/all.txt').write_text(''.join(f'{c}\t{a}\t{b}\n' for c,(a,b) in sorted(spans.items())),encoding='utf-8')
 idx=read('cn_stock_index_bar1d');idx.date=pd.to_datetime(idx.date);indices={}
 for code in ['SH000001','SH000016','SH000300','SH000905','SH000852','SZ399001','SZ399006']:
  q=idx.loc[idx.instrument.eq(code[2:]+'.'+code[:2])].set_index('date').sort_index();assert q.index.is_unique
  q=q[['open','high','low','close','volume','amount']];q['source']='BigQuant';q['factor']=1.;q['prev_close']=q.close.shift();q['change']=q.close/q.prev_close-1
  path=big/'indices'/(code+'.parquet');path.parent.mkdir(exist_ok=True);q.to_parquet(path)
  indices[code]={'status':'ready','path':str(path.relative_to(big)),'first_day':str(q.index.min())[:10],'last_day':str(q.index.max())[:10],'rows':len(q),'source':'BigQuant only'}
 old_report=json.loads((INTEGRATION/'report.json').read_text(encoding='utf-8'));members={};positions={d:i for i,d in enumerate(dates)}
 for market,info in old_report['memberships'].items():
  q=pd.read_parquet(info['path']);q['day']=q.date.dt.strftime('%Y-%m-%d');lines=[]
  for member,g in q.groupby('member_code'):
   days=sorted(g.day);a=b=days[0]
   for day in days[1:]:
    if positions[day]!=positions[b]+1:lines.append((member[-2:]+member[:6],a,b));a=day
    b=day
   lines.append((member[-2:]+member[:6],a,b))
  (big/f'instruments/{market}.txt').write_text(''.join('\t'.join(t)+'\n' for t in sorted(lines)),encoding='utf-8');members[market]=info
 source={'status':'ready','database_id':'bigquant','database_name':'BigQuant 独立库','database_sources':['BigQuant'],'catalog_id':'bigquant-day-'+CAT['release'],'source_root':str(big/'partitions'),'first_day':dates[0],'last_day':dates[-1],'frequencies':['day'],'source_files':len(partitions),'instruments':len(spans),'rows':rows,'partitions':partitions,'price_sources':['BigQuant'],'embedded_status':True,'feature_provider':{'class':'DailyFeatureProvider','module_path':'daily_source'},'quality_version':'bigquant-day-1','factor_conflicts':{},'price_policy':'BigQuant unadjusted OHLC * its own positive adjustment factor; share volume / same factor. Independent scale, no cross-source stitching.','raw_reference_last_day':dates[-1],'uploaded_reference':{'root':str(big),'indices':indices},'bigquant_reference':{'root':str(ROOT/'data/bigquant_reference'),'manifest':'manifest.json','release':CAT['release'],'memberships':members},'source_vintage_verified':False}
 raw={'release':source['catalog_id'],'first_day':source['first_day'],'last_day':source['last_day'],'years':{year:{'path':str(Path(part['path']).relative_to(big)),'rows':part['rows']} for year,part in partitions.items()}}
 dump(big/'raw_manifest.json',raw)
 source['uploaded_reference']['integrated_daily']={'path':'raw_manifest.json','first_day':source['first_day'],'last_day':source['last_day']}
 dump(big/'source.json',source)
 registry={'default':'legacy_three','databases':[{'id':s['database_id'],'name':s['database_name'],'provider':str(root),'first_day':s['first_day'],'last_day':s['last_day'],'raw_last_day':s['raw_reference_last_day'],'sources':s['database_sources'],'catalog_id':s['catalog_id']} for s,root in [(old,legacy),(source,big)]]}
 dump(BASE/'catalog.json',registry);print('Two databases ready',json.dumps(registry,ensure_ascii=False),flush=True)
if __name__=='__main__':main()
