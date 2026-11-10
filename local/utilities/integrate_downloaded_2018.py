"""Import newly downloaded 2018 CSVs as an immutable, reconciled reference release."""
from pathlib import Path
from hashlib import sha256
import io,json,shutil,zipfile
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
NAMES=['raw_daily_2018','stock_status_2018','dividends_2018','csi500_members_2018']
def dump(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
def main():
    sources=[Path('F:/')/(n+'.csv') for n in NAMES]
    sources+=list(Path('F:/').glob('指数基本信息文件120346093*.zip'))
    assert len(sources)==5 and all(p.is_file() for p in sources)
    hashes={p.name:sha256(p.read_bytes()).hexdigest() for p in sources}
    release=sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest()[:16]
    out=ROOT/'data/downloaded_reference'/release
    out.mkdir(parents=True,exist_ok=True)
    tables={n:pd.read_csv(p,dtype={'instrument':str,'member_code':str}) for n,p in zip(NAMES,sources)}
    with zipfile.ZipFile(sources[-1]) as z:
        assert z.testzip() is None
        csvs=[n for n in z.namelist() if n.endswith('.csv')]
        assert len(csvs)==1
        tables['index_info']=pd.read_csv(io.BytesIO(z.read(csvs[0])),dtype=str,encoding='utf-8-sig')
        for name in z.namelist():
            if name.endswith('.txt'): (out/'index_fields.txt').write_bytes(z.read(name))
    report={'release':release,'input_hashes':hashes,'tables':{},'source_identity':'local download; CSV vendor/export provenance not supplied','price_policy':'Keep active OHLC and original factor scale; new raw prices are reconciliation reference. Null-price suspension rows never become tradeable quotes.','pit_status':'Publication dates retained for dividends; actual historical vendor vintages unverified. End-of-day status must not be used at the same day open.'}
    for name,d in tables.items():
        key=['Indexcd'] if name=='index_info' else ['date','member_code'] if name=='csi500_members_2018' else ['date','instrument']
        assert not d.duplicated(key).any(),(name,'duplicate keys')
        assert not d[key].isna().any().any()
        if name!='index_info':
            assert d.date.str.fullmatch(r'2018-\d{2}-\d{2}').all()
            pd.to_datetime(d.date,errors='raise')
            assert d.instrument.str.fullmatch(r'\d{6}\.(SH|SZ)').all()
        if 'member_code' in d: assert d.member_code.str.fullmatch(r'\d{6}\.(SH|SZ)').all()
        record={'path':name+'.parquet','rows':len(d),'key':key,'nulls':{k:int(v) for k,v in d.isna().sum().items()}}
        if 'date' in d: record.update(first_day=d.date.min(),last_day=d.date.max(),sessions=int(d.date.nunique()))
        report['tables'][name]=record
    raw=tables['raw_daily_2018'];status=tables['stock_status_2018'];members=tables['csi500_members_2018'];div=tables['dividends_2018']
    q=raw.merge(status,on=['date','instrument'],validate='one_to_one',how='outer',indicator=True)
    assert q._merge.eq('both').all()
    suspended=q.suspended.eq(1)
    assert (q.loc[suspended,'volume']==0).all() and q.loc[suspended,['open','high','low','close']].isna().all().all()
    live=q.loc[~suspended]
    assert live[['open','high','low','close','volume','amount','adjust_factor']].notna().all().all()
    assert (live[['open','high','low','close','adjust_factor']]>0).all().all()
    assert (live[['volume','amount']]>=0).all().all()
    assert (live.high>=live[['open','close','low']].max(axis=1)-1e-8).all()
    assert (live.low<=live[['open','close','high']].min(axis=1)+1e-8).all()
    assert set(status.suspended)<=set([0,1])
    assert set(status.price_limit_status)<=set([1,2,3])
    assert set(status.st_status)<=set([0,1,2])
    assert div.date.eq(div.ex_date).all()
    assert (pd.to_datetime(div.publish_date)<=pd.to_datetime(div.ex_date)).all()
    marker=ROOT/'data/cn_day_history/source.json'
    source=json.loads(marker.read_text(encoding='utf-8'))
    old=pd.read_parquet(source['partitions']['2018']['path'])
    n=raw.rename(columns={'date':'day'}).assign(code=raw.instrument.str[:6])
    joined=n.merge(old,on=['code','day'],how='outer',suffixes=('_new','_old'),indicator=True,validate='one_to_one')
    both=joined._merge.eq('both');missing_new=joined._merge.eq('right_only');missing_old=joined._merge.eq('left_only')
    differences={}
    for field,tol in [('open',.010001),('high',.010001),('low',.010001),('close',.010001),('volume',.01),('amount',.01)]:
        a,b=joined[field+'_new'],joined[field+'_old']
        bad=both&((a-b).abs().gt(tol)|a.isna().ne(b.isna()))
        differences[field]=int(bad.sum())
        if bad.any(): joined.loc[bad,['day','code',field+'_new',field+'_old']].to_parquet(out/('difference_'+field+'.parquet'),index=False)
    assert all(differences[c]==0 for c in ['open','high','low','close'])
    assert joined.loc[missing_old,'close_new'].isna().all() and joined.loc[missing_old,'volume_new'].eq(0).all()
    joined.loc[missing_new,['day','code','close_old','volume_old']].to_parquet(out/'existing_only.parquet',index=False)
    common=joined.loc[both].copy()
    ratio=common.adjust_factor/common.existing_factor
    factor_step=[]
    for code,g in common.sort_values(['code','day']).groupby('code'):
        a=g.adjust_factor.pct_change(fill_method=None);b=g.existing_factor.pct_change(fill_method=None)
        hit=(a-b).abs().gt(.001)
        if hit.any(): factor_step.append(g.loc[hit,['day','code','adjust_factor','existing_factor']])
    if factor_step: pd.concat(factor_step).to_parquet(out/'factor_step_conflicts.parquet',index=False)
    report['daily_reconciliation']={'existing_rows':len(old),'new_rows':len(raw),'matched_keys':int(both.sum()),'new_suspension_keys':int(missing_old.sum()),'existing_only_keys':int(missing_new.sum()),'differences':differences,'factor_ratio_min':float(ratio.min()),'factor_ratio_max':float(ratio.max()),'factor_step_conflicts':sum(len(x) for x in factor_step),'active_price_rows_added':0,'active_prices_overwritten':0}
    counts=members.groupby('date').size()
    report['membership']={'market':'csi500','index':'SH000905','first_day':counts.index.min(),'last_day':counts.index.max(),'snapshot_dates':len(counts),'rows':len(members),'incomplete_dates':{k:int(v) for k,v in counts[counts.ne(500)].items()},'authoritative_vendor_identity_verified':False}
    report['status']={'suspension_rows':int(suspended.sum()),'codes':int(raw.instrument.nunique()),'raw_state_values':{c:{str(k):int(v) for k,v in status[c].value_counts().items()} for c in status.columns[2:]},'enum_policy':'Original numeric enums retained. No inferred ST/limit labels or same-day-open execution filters.'}
    old_info_manifest=json.loads((ROOT/'data/uploaded_reference/csmar/index_info/manifest.json').read_text(encoding='utf-8'))
    old_info=pd.concat([pd.read_parquet(ROOT/'data/uploaded_reference'/r['path']) for r in old_info_manifest],ignore_index=True)
    new_info=tables['index_info'];matched_info=old_info.merge(new_info,on='Indexcd',suffixes=('_old','_new'))
    report['index_info']={'new_rows':len(new_info),'overlap_rows':len(matched_info),'records':new_info.to_dict('records'),'note':'000501 is a distinct index, not CSI1000 000852; this archive has no index prices or membership.'}
    report['index_info']['overlap_field_conflicts']={c:int((matched_info[c+'_old'].fillna('')!=matched_info[c+'_new'].fillna('')).sum()) for c in ['Idxinfo01','Idxinfo11']}
    for p in sources:
        dest=out/'raw'/p.name;dest.parent.mkdir(exist_ok=True)
        if not dest.exists():shutil.copy2(p,dest)
        assert sha256(dest.read_bytes()).hexdigest()==hashes[p.name]
    for name,d in tables.items():d.to_parquet(out/(name+'.parquet'),index=False)
    dump(out/'manifest.json',report)
    # Publish exact observed membership intervals using the existing trading calendar.
    calendar=(ROOT/'data/cn_day_history/calendars/day.txt').read_text().splitlines()
    positions={d:i for i,d in enumerate(calendar)}
    assert all(d in positions for d in counts.index)
    lines=[]
    for code,g in members.groupby('member_code'):
        days=sorted(g.date);start=last=days[0]
        for day in days[1:]:
            if positions[day]!=positions[last]+1:
                lines.append((code[-2:]+code[:6],start,last));start=day
            last=day
        lines.append((code[-2:]+code[:6],start,last))
    pool=ROOT/'data/cn_day_history/instruments/csi500.txt'
    if pool.exists() and not (out/'csi500.before.txt').exists():shutil.copy2(pool,out/'csi500.before.txt')
    pool.write_text(''.join('\t'.join(line)+'\n' for line in sorted(lines)),encoding='utf-8')
    if not (out/'source.before.json').exists():shutil.copy2(marker,out/'source.before.json')
    source['downloaded_reference']={'root':str(out),'release':release,'manifest':'manifest.json','tables':report['tables'],'membership':report['membership']}
    source['catalog_id']=source['catalog_id'].split('+downloads-')[0]+'+downloads-'+release
    dump(marker,source)
    print(json.dumps(report,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
