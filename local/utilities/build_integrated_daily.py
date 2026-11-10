"""Build a combined, unadjusted daily reference with provenance per record."""
from pathlib import Path
import json
from uuid import uuid4

import numpy as np
import pandas as pd
from filelock import FileLock

from compare_uploaded_daily import KEY, PRICE, VALUES, WORK, dedup
from ingest_uploaded_reference import OUT, write_json


def valid_quotes(data):
    good=np.isfinite(data[PRICE+['volume','amount']]).all(axis=1)
    good &= data.low.gt(0)&data.volume.gt(0)&data.amount.gt(0)
    for name in ('open','close'):
        good &= data[name].between(data.low,data.high)
    return good


def uploaded(source,year):
    directory=WORK/source/year
    if not directory.exists():
        return pd.DataFrame(columns=KEY+VALUES)
    frame,_,_=dedup(pd.read_parquet(directory))
    return frame.loc[valid_quotes(frame)]


def additions(existing,csmar,cnrds,old_last):
    covered=csmar.loc[csmar.day.le(old_last)]
    overlap=covered.merge(cnrds,on=KEY,suffixes=('','_cn'),validate='one_to_one')
    close=np.ones(len(overlap),dtype=bool)
    for name in PRICE:
        close &= (overlap[name]-overlap[name+'_cn']).abs().le(.005001)
    for name,absolute in (('volume',100),('amount',100)):
        close &= (overlap[name]-overlap[name+'_cn']).abs().le(np.maximum(absolute,overlap[name].abs()*.001))
    two_sources=overlap.loc[close,KEY+VALUES].merge(existing[KEY],on=KEY,how='left',indicator=True,validate='one_to_one')
    two_sources=two_sources.loc[two_sources._merge.eq('left_only'),KEY+VALUES].copy()
    two_sources['source']='CSMAR+CNRDS'
    new=csmar.loc[csmar.day.gt(old_last)].copy()
    new['source']='CSMAR'
    return pd.concat([two_sources,new],ignore_index=True)


def main():
    base=OUT/'combined_daily'
    base.mkdir(exist_ok=True)
    with FileLock(str(base/'build.lock'),timeout=0):
        release=base/uuid4().hex[:12]
        release.mkdir()
        files=sorted((WORK/'old').glob('*.parquet'))
        last_file=files[-1]
        old_last=pd.read_parquet(last_file,columns=['day']).day.max()
        sources={p.stem:p for p in files}
        vendor_years={p.name for p in (WORK/'csmar').iterdir() if p.is_dir() and p.name.isdigit()}
        results={}
        totals={'existing':0,'matched_vendor_backfill':0,'new_csmar_dates_rows':0}
        first=None
        last=None
        for year in sorted(set(sources)|vendor_years):
            existing=dedup(pd.read_parquet(sources[year]))[0] if year in sources else pd.DataFrame(columns=KEY+VALUES)
            csmar=uploaded('csmar',year)
            cnrds=uploaded('cnrds',year)
            supplemental=additions(existing,csmar,cnrds,old_last) if not csmar.empty else pd.DataFrame(columns=KEY+VALUES+['source'])
            n_backfill=int(supplemental.source.eq('CSMAR+CNRDS').sum())
            n_new=int(supplemental.source.eq('CSMAR').sum())
            existing=existing.copy()
            existing['volume']*=100
            existing['amount']*=10000
            existing['source']='existing'
            # Cumulative factor scales differ. Only the existing provider factor is published here.
            supplemental['factor']=np.nan
            combined=pd.concat([existing,supplemental],ignore_index=True).rename(columns={'factor':'existing_factor'})
            if combined.duplicated(KEY).any():
                raise ValueError(f'Duplicate integrated quote key: {year}')
            combined=combined.sort_values(['day','code'])
            destination=release/(year+'.parquet')
            combined.to_parquet(destination,compression='zstd',index=False)
            results[year]={'path':destination.relative_to(OUT).as_posix(),'rows':len(combined),
                           'backfill_rows':n_backfill,'after_old_rows':n_new}
            totals['existing']+=len(existing)
            totals['matched_vendor_backfill']+=n_backfill
            totals['new_csmar_dates_rows']+=n_new
            first=min(first or combined.day.min(),combined.day.min())
            last=max(last or combined.day.max(),combined.day.max())
        write_json(base/'manifest.json',{'release':release.name,'first_day':first,'last_day':last,
                   'old_last_day':old_last,'counts':totals,'years':results,'price':'unadjusted',
                   'shares_unit':'shares','amount_unit':'CNY','new_factor':'not mapped across vendors'})
        print(first,last,totals,flush=True)


if __name__=='__main__':
    main()

