"""Validate uploaded benchmarks and reconcile CSI 300 membership snapshots."""
from pathlib import Path
import json
from uuid import uuid4

import numpy as np
import pandas as pd

from ingest_uploaded_reference import ROOT, OUT, write_json

PROVIDER = ROOT / 'data/cn_1min_history'
CODES = {
    'SH000001': ('000001', r'^上证(综合)?指数$|^上证综指$'),
    'SH000016': ('000016', r'^上证50(指数)?$'),
    'SH000300': ('000300', r'^沪深300(指数)?$'),
    'SH000905': ('000905', r'^中证500(指数)?$'),
    'SH000852': ('000852', r'^中证1000(指数)?$'),
    'SZ399001': ('399001', r'^深证成(份)?指(数)?$'),
    'SZ399006': ('399006', r'^创业板指(数)?$'),
}
PRICE = ['open','high','low','close']
VALUES = PRICE + ['volume','amount']


def read_table(key, columns=None, filters=None):
    data = OUT/'csmar'/key
    inventory = json.loads((data/'manifest.json').read_text(encoding='utf-8'))
    return pd.concat([pd.read_parquet(OUT/p['path'], columns=columns, filters=filters) for p in inventory],ignore_index=True)


def legacy_index(manifest, code):
    legacy = Path(manifest['auxiliary']['root'])
    calendar = pd.DatetimeIndex((legacy/'calendars/day.txt').read_text().splitlines())
    fields = {}
    for path in (legacy/'features'/code.lower()).glob('*.day.bin'):
        values = np.fromfile(path, dtype='<f4')
        start = int(values[0])
        fields[path.name.split('.')[0]] = pd.Series(values[1:], index=calendar[start:start+len(values)-1])
    return pd.DataFrame(fields).sort_index()


def contiguous_run(frame, calendar, code):
    frame = frame.reindex(calendar[calendar >= frame.index.min()])
    finite = frame['close'].notna()
    first = finite.idxmax()
    missing = frame.loc[first:,'close'].isna()
    last = missing.idxmax() if missing.any() else None
    frame = frame.loc[first:] if last is None else frame.loc[(frame.index >= first) & (frame.index < last)]
    if frame.empty:
        raise ValueError(f'No contiguous coverage for {code}')
    return frame


def reconcile_index(manifest, calendar, out):
    keys = ['Indexcd','Idxtrd01', *[f'Idxtrd0{i}' for i in range(2,8)],'Idxtrd09']
    table = read_table('index_day',keys,[('Indexcd','in',[a for a,b in CODES.values()])])
    table.columns=['code','date',*VALUES,'name']
    table['date']=pd.to_datetime(table.date,format='%Y-%m-%d',errors='coerce')
    for name in VALUES:
        table[name]=pd.to_numeric(table[name],errors='coerce')
    table[['volume','amount']]*=10000
    results = {}
    for code,(symbol,name) in CODES.items():
        rows=table.loc[table.code.eq(symbol) & table.name.str.fullmatch(name,na=False) & table.date.notna(),['date',*VALUES]]
        raw_rows=len(rows)
        rows=rows.drop_duplicates()
        duplicate=rows.duplicated('date',keep=False)
        duplicate_dates=rows.loc[duplicate,'date'].dt.strftime('%Y-%m-%d').unique().tolist()
        rows=rows.loc[~duplicate].set_index('date').sort_index()
        valid = np.isfinite(rows[VALUES]).all(axis=1) & rows.low.gt(0) & rows.volume.ge(0) & rows.amount.ge(0)
        for col in ('open','close'):
            valid &= rows[col].between(rows.low,rows.high)
        rows=rows.loc[valid]
        if rows.empty:
            results[code]={'status':'unavailable','source_rows':raw_rows,'conflicting_dates':duplicate_dates}
            continue
        raw_last=str(rows.index.max().date())
        off_calendar=int((~rows.index.isin(calendar)).sum())
        rows=rows.loc[rows.index.isin(calendar)]
        note={'status':'ready','source_rows':raw_rows,'vendor_dates':len(rows),'conflicting_dates':duplicate_dates,
              'vendor_first':str(rows.index.min().date()),'vendor_last':raw_last,'excluded_off_calendar_dates':off_calendar}
        rows['source']='CSMAR'
        if code == 'SH000300':
            old=legacy_index(manifest,code)
            joined=old[['close']].join(rows[['close']],how='inner',lsuffix='_old',rsuffix='_new').dropna()
            ratio=joined.close_new/joined.close_old
            scale=float(ratio.median())
            deviation=(ratio/scale-1).abs()
            ret=joined.pct_change(fill_method=None).dropna()
            result={'matched_dates':len(joined),'scale':scale,'max_scaled_close_relative_error':float(deviation.max()),
                    'p99_scaled_close_relative_error':float(deviation.quantile(.99)),
                    'return_difference_gt_1bp':int((ret.close_old-ret.close_new).abs().gt(.0001).sum())}
            note['old_overlap']=result
            if len(joined)>=60 and deviation.max()<=.0005 and result['return_difference_gt_1bp']<=2:
                early=old.reindex(columns=VALUES).loc[old.index<rows.index.min()].copy()
                early=early.loc[early.index.isin(calendar) & early.close.notna()]
                early[PRICE]*=scale
                early[['volume','amount']]=np.nan
                early['source']='cn_demo_scaled'
                rows=pd.concat([early,rows]).sort_index()
        active=contiguous_run(rows,calendar,code)
        active['factor']=1.0
        active['change']=active.close.pct_change(fill_method=None)
        active['prev_close']=active.close.shift(1)
        file=out/(code+'.parquet')
        temp=file.with_suffix('.tmp')
        active.to_parquet(temp,compression='zstd')
        temp.replace(file)
        results[code]={**note,'path':str(file.relative_to(OUT)),'first_day':str(active.index.min().date()),
                       'last_day':str(active.index.max().date()),'rows':len(active)}
        print(code,results[code],flush=True)
    return results


def reconcile_membership(calendar, out):
    columns=['Indexcd','Enddt','Stkcd','Weight']
    weights=read_table('index_weight',columns,[('Indexcd','in',['000300','000905','000852','000906'])])
    weights.columns=['index','date','stock','weight']
    weights['weight']=pd.to_numeric(weights.weight,errors='coerce')
    weights=weights.loc[weights.stock.str.fullmatch(r'\d{6}',na=False) & weights.date.str.fullmatch(r'\d{4}-\d{2}-\d{2}',na=False)]
    weights=weights.drop_duplicates()
    counts=weights.groupby(['index','date']).agg(rows=('stock','size'),stocks=('stock','nunique'),weight_sum=('weight','sum'))
    events=read_table('index_change', ['Indexcd','Chgsmp01','Chgsmp02','Chgsmp04','Chgsmp05','Chgsmp06','Chgsmp07'],
                      [('Indexcd','in',['000300','000905','000852'])])
    events.columns=['index','effective_date','stock','change','security_type','announcement_date','exchange']
    events=events.drop_duplicates().sort_values(['index','effective_date','stock'])
    events.to_parquet(out/'membership_events.parquet',compression='zstd',index=False)
    stats={}
    spans = [line.split() for line in (PROVIDER/'instruments/csi300.txt').read_text().splitlines()]
    for index,target in [('000300',300),('000905',500),('000852',1000),('000906',800)]:
        if index not in counts.index.get_level_values(0):
            changes=events.loc[events['index'].eq(index)]
            stats[index]={'complete_snapshots':0,'event_rows':len(changes),'event_first':changes.effective_date.min() if len(changes) else None,'event_last':changes.effective_date.max() if len(changes) else None}
            continue
        group=counts.loc[index]
        full=group.index[(group.stocks==target)&(group.rows==target)&group.weight_sum.between(98,102)].tolist()
        weight=weights.loc[weights['index'].eq(index) & weights.date.isin(full)].copy()
        weight.to_parquet(out/('membership_'+index+'.parquet'),compression='zstd',index=False)
        changes=events.loc[events['index'].eq(index)]
        summary={'first_snapshot':group.index.min(),'last_snapshot':group.index.max(),'snapshot_dates':len(group),
                 'complete_snapshots':len(full),'first_complete':min(full,default=None),'last_complete':max(full,default=None),
                 'event_rows':len(changes),'event_first':changes.effective_date.min() if len(changes) else None,
                 'event_last':changes.effective_date.max() if len(changes) else None}
        if index=='000300':
            matches=[]
            for date,rows in weight.loc[weight.date.le('2021-06-11') & weight.date.ge('2009-01-05')].groupby('date'):
                old={code[2:] for code,first,last in spans if first<=date<=last}
                new=set(rows.stock)
                matches.append({'date':date,'old_size':len(old),'new_size':len(new),'common':len(old&new),
                                'old_only':sorted(old-new),'new_only':sorted(new-old)})
            write_json(out/'membership_overlap_000300.json',matches)
            summary['legacy_compared_dates']=len(matches)
            summary['legacy_identical_dates']=sum(not row['old_only'] and not row['new_only'] for row in matches)
        stats[index]=summary
        print('membership',index,summary,flush=True)
    return stats


def main():
    manifest=json.loads((PROVIDER/'source.json').read_text(encoding='utf-8'))
    calendar=pd.DatetimeIndex((PROVIDER/'calendars/day.txt').read_text().splitlines())
    base=OUT/'qlib_reference'
    out=base/uuid4().hex[:12]
    out.mkdir(parents=True)
    results=reconcile_index(manifest,calendar,out)
    members=reconcile_membership(calendar,out)
    write_json(base/'reference_comparison.json',{'release':out.name,'catalog_id':manifest['catalog_id'],'indices':results,'membership':members})


if __name__=='__main__':
    main()


