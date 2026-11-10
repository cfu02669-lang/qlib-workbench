"""Reconcile specified BigQuant exports and publish additive source references."""
from pathlib import Path
from collections import defaultdict
import sys,json,copy
import numpy as np
import pandas as pd
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from ingest_bigquant_exports import dump
BASE=ROOT/'data/bigquant_reference';MAN=json.loads((BASE/'manifest.json').read_text(encoding='utf-8'))
OUT=BASE/'integration'/MAN['release'];OUT.mkdir(parents=True,exist_ok=True)
KEY=['code','day'];PRICE=['open','high','low','close'];VALUES=PRICE+['volume','amount']
def read(table,columns=None,filters=None,year=None):
 parts=MAN['tables'][table]['parts'];frames=[]
 for p in parts:
  if not p['rows']:continue
  if year and (p['actual_first'][:4]>year or p['actual_last'][:4]<year):continue
  frames.append(pd.read_parquet(p['path'],columns=columns,filters=filters))
 return pd.concat(frames,ignore_index=True) if frames else pd.DataFrame(columns=columns or MAN['tables'][table]['columns'])
def canonical(d):
 d=d.copy();d['code']=d.instrument.str[:6];d['day']=pd.to_datetime(d.date).dt.strftime('%Y-%m-%d');return d

def valid(d):
 return np.isfinite(d[VALUES]).all(axis=1)&d.low.gt(0)&d.volume.gt(0)&d.amount.gt(0)&d.open.between(d.low,d.high)&d.close.between(d.low,d.high)
def pairwise(new,other,label,year):
 other=other[KEY+VALUES].drop_duplicates();conflict=other.duplicated(KEY,keep=False);nconf=int(conflict.sum());other=other.loc[~conflict]
 pair=new[KEY+VALUES].merge(other,on=KEY,how='outer',suffixes=('_new','_reference'),indicator=True,validate='one_to_one')
 both=pair._merge.eq('both');flags=np.zeros(len(pair),dtype=np.uint8);eligible=both.copy()
 for c in PRICE:
  a,b=pair[c+'_new'],pair[c+'_reference'];ok=np.isfinite(a)&np.isfinite(b)&a.gt(0)&b.gt(0);eligible&=ok;flags|=np.asarray(both&ok&((a-b).abs()>.010001),dtype=np.uint8)
 stats={'new_rows':len(new),'reference_unique_rows':len(other),'reference_conflicting_rows_excluded':nconf,'overlap':int(both.sum()),'new_only':int(pair._merge.eq('left_only').sum()),'reference_only':int(pair._merge.eq('right_only').sum()),'ohlc_comparable':int(eligible.sum()),'ohlc_diff':int(((flags&1)>0).sum())}
 for bit,c in [(2,'volume'),(4,'amount')]:
  a,b=pair[c+'_new'],pair[c+'_reference'];ok=both&np.isfinite(a)&np.isfinite(b)&a.ge(0)&b.ge(0);bad=ok&((a-b).abs()>np.maximum(100,np.maximum(a.abs(),b.abs())*.01));stats[c+'_diff']=int(bad.sum());flags|=np.asarray(bad,dtype=np.uint8)*bit
 pair['difference_flags']=flags
 if (flags!=0).any():pair.loc[flags!=0].to_parquet(OUT/f'{label}_{year}_conflicts.parquet',index=False)
 return stats

def main():
 marker=ROOT/'data/cn_day_history/source.json';source=json.loads(marker.read_text(encoding='utf-8'))
 if (OUT/'report.json').exists() and source.get('bigquant_reference',{}).get('integration_complete'):
  print('Already published',MAN['release']);return
 if not (OUT/'source.before.json').exists():dump(OUT/'source.before.json',source)
 raw_marker=ROOT/'data/uploaded_reference/combined_daily/manifest.json';saved_manifest=OUT/'combined_daily.before.json';raw_manifest=json.loads((saved_manifest if saved_manifest.exists() else raw_marker).read_text(encoding='utf-8'))
 if not saved_manifest.exists():dump(saved_manifest,raw_manifest)
 report={'release':MAN['release'],'stock':{},'benchmarks':{},'memberships':{},'policy':'Retain existing overlap quotes and factor scale. Add raw new dates only. Futures/options/fund/industry kept in source layer; ML factors deferred.'}
 rawparts=[]
 for year in [str(y) for y in range(2016,2027)]:
  d=canonical(read('cn_stock_real_bar1d',columns=['date','instrument']+VALUES+['adjust_factor'],year=year));assert not d.duplicated(KEY).any()
  bad=~valid(d);good=d.loc[~bad].copy()
  good.to_parquet(OUT/f'raw_{year}.parquet',index=False)
  old=pd.read_parquet(ROOT/'data/uploaded_reference'/raw_manifest['years'][year]['path'])
  stats={'rows':len(d),'valid_quotes':len(good),'nontradable_or_invalid_rows':int(bad.sum()),'first_day':d.day.min(),'last_day':d.day.max(),'vs_integrated':pairwise(good,old,'integrated',year)}
  for vendor in ['csmar','cnrds']:
   path=ROOT/f'data/uploaded_reference/reconciliation/{vendor}/{year}'
   stats['vs_'+vendor]=pairwise(good,pd.read_parquet(path),vendor,year) if path.is_dir() else {'overlap':0,'reason':'No vendor partition for this year'}
  report['stock'][year]=stats
  new=good.loc[good.day.gt(raw_manifest['last_day']),KEY+VALUES].copy()
  if len(new):new['source']='BigQuant';new['existing_factor']=np.nan;rawparts.append(new)
  print('Compared stocks',year,'valid',len(good),'old diffs',stats['vs_integrated']['ohlc_diff'],flush=True)
 if rawparts:
  add=pd.concat(rawparts,ignore_index=True)
  assert not add.duplicated(KEY).any()
  rawnew=copy.deepcopy(raw_manifest);rawnew['release']='bigquant-'+MAN['release'];rawnew['counts']['new_bigquant_dates_rows']=len(add)
  newdir=ROOT/'data/uploaded_reference/combined_daily'/rawnew['release'];newdir.mkdir(exist_ok=True)
  for year,g in add.groupby(add.day.str[:4]):
   previous=pd.read_parquet(ROOT/'data/uploaded_reference'/raw_manifest['years'][year]['path']) if year in raw_manifest['years'] else pd.DataFrame(columns=g.columns)
   merged=pd.concat([previous,g],ignore_index=True).sort_values(['day','code']);assert not merged.duplicated(KEY).any()
   target=newdir/(year+'.parquet');merged.to_parquet(target,index=False,compression='zstd')
   rawnew['years'][year]={'path':target.relative_to(ROOT/'data/uploaded_reference').as_posix(),'rows':len(merged),'bigquant_added':len(g)}
  rawnew['last_day']=add.day.max();dump(raw_marker,rawnew)
  source['raw_reference_last_day']=rawnew['last_day'];source['uploaded_reference']['integrated_daily']['last_day']=rawnew['last_day']
  report['raw_additions']={'rows':len(add),'first_day':add.day.min(),'last_day':add.day.max(),'active_adjusted_calendar_extended':False}
 # Admission of historical index backfills is based on actual price overlap.
 idx=read('cn_stock_index_bar1d');idx['date']=pd.to_datetime(idx.date)
 reference=source['uploaded_reference'];refroot=Path(reference['root']);refout=refroot/'qlib_reference'/('bigquant_'+MAN['release']);refout.mkdir(exist_ok=True)
 calendar=pd.DatetimeIndex(pd.to_datetime((ROOT/'data/cn_day_history/calendars/day.txt').read_text().splitlines()))
 for code,meta in reference['indices'].items():
  instrument=code[2:]+'.'+code[:2];new=idx.loc[idx.instrument.eq(instrument)].set_index('date');assert new.index.is_unique
  old=pd.read_parquet(refroot/meta['path']);overlap=old.index.intersection(new.index)
  a=old.loc[overlap,'close'];b=new.loc[overlap,'close'];bad=(a/b-1).abs().gt(.0002)
  stat={'overlap':len(overlap),'close_relative_diff_gt_2bp':int(bad.sum()),'new_actual_first':str(new.index.min())[:10],'new_actual_last':str(new.index.max())[:10]}
  if not len(overlap) or bad.any():stat['status']='reference_only_conflicts_not_overwritten';report['benchmarks'][code]=stat;continue
  fresh=new.loc[new.index.isin(calendar)&~new.index.isin(old.index),VALUES].copy();fresh['source']='BigQuant';fresh['factor']=1.
  combined=pd.concat([old,fresh]).sort_index();combined['prev_close']=combined.close.shift(1);combined['change']=combined.close/combined.prev_close-1
  dest=refout/(code+'.parquet');combined.to_parquet(dest)
  reference['indices'][code]={**meta,'path':str(dest.relative_to(refroot)),'first_day':str(combined.index.min())[:10],'last_day':str(combined.index.max())[:10],'rows':len(combined),'bigquant_backfilled_rows':len(fresh)}
  stat.update(status='published',added_rows=len(fresh),first_day=str(combined.index.min())[:10],last_day=str(combined.index.max())[:10]);report['benchmarks'][code]=stat
 # Exact observed CSI memberships; no extrapolation from snapshot names or current constituents.
 selected=read('cn_stock_index_component',columns=['date','instrument','member_code'],filters=[('instrument','in',['000300.SH','000905.SH','000852.SH'])]);selected['date']=pd.to_datetime(selected.date)
 assert not selected.duplicated(['date','instrument','member_code']).any()
 market_specs={'csi300':('000300.SH',300),'csi500':('000905.SH',500),'csi1000':('000852.SH',1000)}
 for market,(code,expected) in market_specs.items():
  data=selected.loc[selected.instrument.eq(code)].copy();data.to_parquet(OUT/(market+'_snapshots.parquet'),index=False)
  counts=data.groupby('date').size();stat={'path':str(OUT/(market+'_snapshots.parquet')),'first_day':str(counts.index.min())[:10],'last_day':str(counts.index.max())[:10],'snapshot_days':len(counts),'rows':len(data),'expected_members':expected,'incomplete_dates':{str(k)[:10]:int(v) for k,v in counts[counts.ne(expected)].items()},'source':'BigQuant direct observed snapshots; publication vintages not verified'}
  valid_data=data.loc[data.date.isin(calendar)];positions={d:i for i,d in enumerate(calendar)};lines=[]
  for member,g in valid_data.groupby('member_code'):
   dates=sorted(g.date);start=last=dates[0]
   for day in dates[1:]:
    if positions[day]!=positions[last]+1:lines.append((member[-2:]+member[:6],str(start)[:10],str(last)[:10]));start=day
    last=day
   lines.append((member[-2:]+member[:6],str(start)[:10],str(last)[:10]))
  dest=ROOT/f'data/cn_day_history/instruments/{market}.txt'
  if dest.exists() and not (OUT/(market+'.before.txt')).exists(): (OUT/(market+'.before.txt')).write_bytes(dest.read_bytes())
  # Keep verified older membership history only before the new export coverage.
  if market=='csi300' and dest.exists():
   cutoff=str(calendar[calendar<pd.Timestamp(stat['first_day'])][-1])[:10]
   for line in (OUT/(market+'.before.txt')).read_text().splitlines():
    c,a,b=line.split('\t')
    if a<=cutoff:lines.append((c,a,min(b,cutoff)))
  dest.write_text(''.join('\t'.join(v)+'\n' for v in sorted(lines)),encoding='utf-8');report['memberships'][market]=stat
 source['bigquant_reference']={'root':str(BASE),'manifest':'manifest.json','release':MAN['release'],'integration_complete':True,'integration_report':str(OUT/'report.json'),'memberships':report['memberships']}
 source['catalog_id']=source['catalog_id'].split('+bigquant-')[0]+'+bigquant-'+MAN['release']
 dump(OUT/'report.json',report);dump(marker,source)
 print('Published integration',MAN['release'],'raw additions',report.get('raw_additions'),flush=True)
if __name__=='__main__':main()
