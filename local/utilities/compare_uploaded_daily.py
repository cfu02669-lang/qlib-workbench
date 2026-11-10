"""Reconcile vendor unadjusted daily quotes with the existing daily reference."""
from argparse import ArgumentParser
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.csv as csv
import pyarrow.parquet as pq
from filelock import FileLock

from ingest_uploaded_reference import ROOT, OUT, write_json

OLD = ROOT.parents[1] / '历史数据' / '每日日线' / '按交易日'
WORK = OUT / 'reconciliation'
KEY = ['code','day']
PRICE = ['open','high','low','close']
VALUES = PRICE + ['volume','amount','factor']
OLD_NAMES = ['股票代码','开盘价（元）','最高价（元）','最低价（元）','收盘价（元）','成交量（手）','成交额（万元）','复权因子']
OLD_TYPES = {OLD_NAMES[0]:pa.string(), **dict.fromkeys(OLD_NAMES[1:],pa.float64())}
READ = csv.ReadOptions(use_threads=False)
CONVERT = csv.ConvertOptions(include_columns=OLD_NAMES,column_types=OLD_TYPES)
VENDOR = {
    'csmar': ['Stkcd','Trddt','Opnprc','Hiprc','Loprc','Clsprc','Dnshrtrd','Dnvaltrd','Adjprcwd','Filling','Markettype'],
    'cnrds': ['Scode','Trddt','Dopnprc','Dhiprc','Dloprc','Dclsprc','Dtrdvol','Dtrdamt','Adclsprc'],
}


def read_old(path):
    table = csv.read_csv(path, read_options=READ, convert_options=CONVERT).rename_columns(['code', *VALUES])
    stamp = path.name[:8]
    return table.append_column('day', pa.array([f'{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}'] * len(table), type=pa.string()))


def stage_old():
    dest = WORK / 'old'
    dest.mkdir(parents=True, exist_ok=True)
    for folder in sorted(OLD.iterdir()):
        if not folder.is_dir() or not folder.name.isdigit():
            continue
        paths = sorted(folder.glob('*.csv'))
        target = dest / (folder.name + '.parquet')
        signatures = [[p.name,p.stat().st_size,p.stat().st_mtime_ns] for p in paths]
        marker = target.with_suffix('.json')
        if target.exists() and marker.exists() and json.loads(marker.read_text(encoding='utf-8')) == signatures:
            continue
        with ThreadPoolExecutor(max_workers=4) as pool:
            table = pa.concat_tables(list(pool.map(read_old, paths)))
        temp = target.with_suffix('.tmp')
        pq.write_table(table,temp,compression='zstd')
        temp.replace(target)
        write_json(marker,signatures)
        print('old',folder.name,len(table),flush=True)


def stage_vendor(source):
    raw = OUT/source/'stock_day'
    parts = json.loads((raw/'manifest.json').read_text(encoding='utf-8'))
    staged = WORK / source
    staged.mkdir(parents=True, exist_ok=True)
    for i, part in enumerate(parts):
        prefix = f'{i:03}'
        marker = staged/(prefix+'.json')
        if marker.exists() and json.loads(marker.read_text(encoding='utf-8')) == part:
            continue
        names = VENDOR[source]
        frame = pd.read_parquet(OUT/part['path'], columns=names)
        if source == 'csmar':
            frame = frame.loc[frame.Filling.eq('0') & frame.Markettype.isin(['1','4','16','32','64'])].iloc[:,:9]
        frame.columns = KEY + PRICE + ['volume','amount','adjusted_close']
        frame = frame.loc[frame.code.str.fullmatch(r'\d{6}',na=False) & frame.day.str.fullmatch(r'\d{4}-\d{2}-\d{2}',na=False)].copy()
        for column in PRICE + ['volume','amount','adjusted_close']:
            frame[column] = pd.to_numeric(frame[column], errors='coerce')
        frame['factor'] = frame.adjusted_close / frame.close.where(frame.close > 0)
        frame = frame.drop(columns='adjusted_close')
        for year, data in frame.groupby(frame.day.str[:4],sort=False):
            directory = staged / year
            directory.mkdir(exist_ok=True)
            target = directory/(prefix+'.parquet')
            temp = target.with_suffix('.tmp')
            data.to_parquet(temp,compression='zstd',index=False)
            temp.replace(target)
        write_json(marker,part)
        print('normalized',source,i+1,'/',len(parts),len(frame),flush=True)


def dedup(frame):
    size = len(frame)
    frame = frame.drop_duplicates()
    conflict = frame.duplicated(KEY,keep=False)
    return frame.loc[~conflict], size-len(frame), int(conflict.sum())


def compare(source):
    stage_vendor(source)
    output = WORK / (source + '_differences')
    output.mkdir(exist_ok=True)
    totals = defaultdict(int)
    annual = {}
    coverage = []
    date_first = None
    date_last = None
    previous_tail = None
    prior_day = None
    for folder in sorted((WORK/source).iterdir()):
        if not folder.is_dir() or not folder.name.isdigit():
            continue
        year = folder.name
        new, new_dup, new_conflict = dedup(pd.read_parquet(folder))
        if new.empty:
            continue
        date_first = min(date_first or new.day.min(), new.day.min())
        date_last = max(date_last or new.day.max(), new.day.max())
        old_path = WORK/'old'/(year+'.parquet')
        if not old_path.exists():
            coverage.append({'year':year,'vendor_rows':len(new),'existing_year':False})
            continue
        old, old_dup, old_conflict = dedup(pd.read_parquet(old_path))
        old['volume'] *= 100
        old['amount'] *= 10000
        start,end = new.day.min(),new.day.max()
        old = old.loc[old.day.between(start,end)]
        compare_dates = sorted(set(old.day))
        merged = old.merge(new,on=KEY,how='outer',suffixes=('_old','_new'),indicator=True,validate='one_to_one')
        both = merged.loc[merged._merge.eq('both')].drop(columns='_merge').sort_values(KEY)
        n_old_only = int(merged._merge.eq('left_only').sum())
        n_new_only = int(merged._merge.eq('right_only').sum())
        del merged
        price_flags = np.zeros(len(both),dtype=np.uint8)
        price_eligible = np.ones(len(both),dtype=bool)
        for price in PRICE:
            a,b=both[price+'_old'],both[price+'_new']
            eligible=np.isfinite(a)&np.isfinite(b)&a.gt(0)&b.gt(0)
            price_flags |= np.asarray(eligible & ((a-b).abs()>.010001),dtype=np.uint8)
            price_eligible &= eligible
        stats = dict(vendor_rows=len(new), existing_rows=len(old), overlap=len(both), existing_only=n_old_only,
                     vendor_only=n_new_only, vendor_duplicate_rows=new_dup, vendor_conflict_rows=new_conflict,
                     existing_duplicate_rows=old_dup, existing_conflict_rows=old_conflict,
                     ohlc_comparable=int(price_eligible.sum()), ohlc_gt_one_cent=int(price_flags.sum()))
        flags=price_flags
        for bit,name,minimum in [(2,'volume',100),(4,'amount',100)]:
            a,b=both[name+'_old'],both[name+'_new']
            valid=np.isfinite(a)&np.isfinite(b)&a.ge(0)&b.ge(0)
            diff=valid & ((a-b).abs()>np.maximum(minimum, a.abs()*.01))
            stats[name+'_comparable']=int(valid.sum())
            stats[name+'_diff']=int(diff.sum())
            flags |= np.asarray(diff,dtype=np.uint8)*bit
        grouped = both.groupby('code',sort=False)
        date_prev = grouped.day.shift(1)
        factor_old_prev = grouped.factor_old.shift(1)
        factor_new_prev = grouped.factor_new.shift(1)
        if previous_tail is not None:
            first = date_prev.isna()
            codes = both.loc[first,'code']
            date_prev.loc[first] = codes.map(previous_tail.day)
            factor_old_prev.loc[first] = codes.map(previous_tail.factor_old)
            factor_new_prev.loc[first] = codes.map(previous_tail.factor_new)
        prev = dict(zip(compare_dates[1:],compare_dates))
        if prior_day and compare_dates:
            prev[compare_dates[0]]=prior_day
        both['factor_step_old'] = both.factor_old/factor_old_prev
        both['factor_step_new'] = both.factor_new/factor_new_prev
        steps = date_prev.eq(both.day.map(prev)) & both.factor_step_old.gt(0) & both.factor_step_new.gt(0)
        diff = steps & ((both.factor_step_old/both.factor_step_new-1).abs()>.001)
        stats['factor_steps_comparable']=int(steps.sum())
        stats['factor_step_diff']=int(diff.sum())
        flags |= np.asarray(diff,dtype=np.uint8)*8
        both['flags']=flags
        both.loc[flags != 0].to_parquet(output/(year+'.parquet'),compression='zstd',index=False)
        previous_tail = both.drop_duplicates('code',keep='last').set_index('code')[['day','factor_old','factor_new']]
        if compare_dates:
            prior_day = compare_dates[-1]
        annual[year]=stats
        for key,value in stats.items():
            totals[key]+=value
        print('compare',source,year,stats['overlap'],stats['ohlc_gt_one_cent'],stats['volume_diff'],flush=True)
    write_json(WORK/(source+'_comparison.json'),dict(source=source, first_day=date_first,last_day=date_last,
               counts=dict(totals),years=annual,years_outside_old=coverage,
               tolerances={'OHLC_yuan':.01,'volume_floor_shares':100,'amount_floor_yuan':100,'relative_volume_amount':.01,
                           'relative_factor_step':.001}, flags={'1':'OHLC','2':'volume','4':'amount','8':'factor_step'}))


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['stage-old','csmar','cnrds'])
    args=parser.parse_args()
    WORK.mkdir(parents=True,exist_ok=True)
    with FileLock(str(WORK/(args.action+'.lock')), timeout=0):
        if args.action=='stage-old':
            stage_old()
        else:
            compare(args.action)


if __name__=='__main__':
    main()

