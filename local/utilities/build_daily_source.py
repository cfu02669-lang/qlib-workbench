"""Create a day-only entry without any dependency on unpacked minute records."""
from pathlib import Path
from hashlib import sha256
import json
import sys
import shutil

import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def write(path,data):
    temp=path.with_suffix('.tmp')
    temp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    temp.replace(path)


def main():
    old=ROOT/'data/cn_1min_history'
    old_manifest=json.loads((old/'source.json').read_text(encoding='utf-8'))
    upload=Path(old_manifest['uploaded_reference']['root'])
    combined=json.loads((upload/'combined_daily/manifest.json').read_text(encoding='utf-8'))
    out=ROOT/'data/cn_day_history'
    out.mkdir(exist_ok=True)
    (out/'calendars').mkdir(exist_ok=True)
    (out/'instruments').mkdir(exist_ok=True)
    (out/'features').mkdir(exist_ok=True)
    shutil.copyfile(old/'calendars/day.txt',out/'calendars/day.txt')
    shutil.copyfile(old/'instruments/csi300.txt',out/'instruments/csi300.txt')
    mapping={}
    for line in (old/'instruments/all.txt').read_text().splitlines():
        code=line.split('\t')[0]
        mapping[code[2:]]=code
    items=json.loads((upload/'csmar/security/manifest.json').read_text(encoding='utf-8'))
    master=pd.concat([pd.read_parquet(upload/x['path'],columns=['Stkcd','Markettype','Listdt']) for x in items])
    markets={'1':'SH','4':'SZ','16':'SZ','32':'SH','64':'BJ'}
    listings={}
    for row in master.itertuples():
        if row.Markettype in markets:
            code=markets[row.Markettype]+row.Stkcd
            mapping.setdefault(row.Stkcd,code)
            if isinstance(row.Listdt,str) and len(row.Listdt)==10:
                listings[code]=row.Listdt
    spans={};partitions={}
    for year,item in combined['years'].items():
        if year<old_manifest['first_day'][:4] or year>old_manifest['last_day'][:4]:
            continue
        path=(upload/item['path']).resolve()
        frame=pd.read_parquet(path,columns=['code','day','source'])
        frame=frame.loc[frame.source.eq('existing')&frame.day.between(old_manifest['first_day'],old_manifest['last_day'])]
        for code,values in frame.groupby('code',sort=False).day.agg(['min','max']).iterrows():
            symbol=mapping.get(code)
            if not symbol:
                continue
            first=max(values['min'],listings.get(symbol,values['min']))
            last=values['max']
            if first>last:
                continue
            previous=spans.get(symbol,(first,last))
            spans[symbol]=(min(previous[0],first),max(previous[1],last))
        stat=path.stat()
        partitions[year]={'path':str(path),'size':stat.st_size,'mtime_ns':stat.st_mtime_ns}
    (out/'instruments/all.txt').write_text(''.join(f'{code}\t{a}\t{b}\n' for code,(a,b) in sorted(spans.items())),encoding='utf-8')
    identity=sha256(json.dumps(partitions,sort_keys=True).encode()).hexdigest()[:20]
    manifest={'status':'ready','catalog_id':'daily-'+identity,'source_root':str(upload/'combined_daily'),
              'first_day':old_manifest['first_day'],'last_day':old_manifest['last_day'],'frequencies':['day'],
              'instruments':len(spans),'source_files':len(partitions),'partitions':partitions,
              'feature_provider':{'class':'DailyFeatureProvider','module_path':'daily_source'},
              'auxiliary':old_manifest['auxiliary'],'uploaded_reference':old_manifest['uploaded_reference'],
              'factor_conflicts':old_manifest.get('quality_repairs',{}).get('factor_conflicts',{}),
              'quality_version':'daily-1','raw_reference_last_day':combined['last_day'],
              'price_policy':'独立日线原价乘原日线因子，成交量反向调整，异常价与无成交占位隔离。',
              'quality_policy':'沿用日线字段校验与已知跨库因子冲突隔离；盘后分钟数据不参与日线读取。'}
    write(out/'source.json',manifest)
    print('DAILY_READY',len(spans),len(partitions),manifest['first_day'],manifest['last_day'],flush=True)


if __name__=='__main__':
    main()

