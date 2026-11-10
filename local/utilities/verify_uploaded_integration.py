"""Verify the combined reference and publish its import receipt."""
from contextlib import closing
from pathlib import Path
import json
import sqlite3
import sys

import numpy as np

from ingest_uploaded_reference import ROOT, OUT, GROUPS, write_json
sys.path.insert(0,str(ROOT))
from data_access import read_integrated_daily, read_uploaded_table, source_status


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def main():
    manifest=load(OUT/'combined_daily/manifest.json')
    new=read_integrated_daily('2026-10-01',manifest['last_day'])
    assert len(new)==manifest['counts']['new_csmar_dates_rows']
    assert len(new)>0 and new.source.eq('CSMAR').all() and new.existing_factor.isna().all()
    assert not new.duplicated(['day','code']).any()
    assert np.isfinite(new[['open','high','low','close','volume','amount']]).all().all()
    symbol='601857'
    old=read_integrated_daily('2018-04-25','2018-04-25',codes=[symbol])
    assert len(old)==1 and old.source.iloc[0]=='existing'
    vendor=read_uploaded_table('csmar','stock_day',columns=['Stkcd','Trddt','Clsprc','Filling'],
             filters=[('Stkcd','=',symbol),('Trddt','=',manifest['last_day']),('Filling','=','0')])
    assert len(vendor)==1
    assert new.loc[new.code.eq(symbol)&new.day.eq(manifest['last_day']),'close'].iloc[0] == float(vendor.Clsprc.iloc[0])
    with closing(sqlite3.connect(f"file:{(OUT/'catalog.sqlite').as_posix()}?mode=ro",uri=True)) as db:
        assert db.execute('pragma integrity_check').fetchone()==('ok',)
        archives=dict(db.execute('select kind,count(*) from archives group by kind').fetchall())
        copies=dict(db.execute('select a.kind,count(*) from copies c join archives a on a.sha256=c.sha256 group by a.kind').fetchall())
        members=db.execute('select count(*) from members').fetchone()[0]
    tables={}
    for group,names in GROUPS.items():
        source='cnrds' if group=='cnrds' else 'csmar'
        for name in names:
            parts=load(OUT/source/name/'manifest.json')
            tables[f'{source}/{name}']={'rows':sum(part['rows'] for part in parts),'parts':len(parts)}
    src=source_status()
    comparison={}
    for source in ('csmar','cnrds'):
        result=load(OUT/f'reconciliation/{source}_comparison.json')
        comparison[source]={k:result[k] for k in ('first_day','last_day','counts')}
    reference=load(OUT/'qlib_reference/reference_comparison.json')
    receipt={'archive_files':copies,'unique_archive_files':archives,'archive_members':members,
             'materialized_tables':tables,'daily':{k:manifest[k] for k in ('first_day','last_day','old_last_day','counts')},
             'added_trade_dates':sorted(new.day.unique()),'daily_comparison':comparison,'reference':reference,
             'events':load(OUT/'reconciliation/event_comparison.json'),
             'inferred_membership':load(OUT/'qlib_reference'/reference['release']/'membership_000300_inference.json')}
    write_json(OUT/'integration_report.json',receipt)
    root=Path(src['provider'])
    marker=root/'source.json'
    current=load(marker)
    assert current['uploaded_reference']['release']==reference['release']
    current['uploaded_reference'].update(
        integration_report='integration_report.json', materialized_tables=len(tables),
        integrated_daily={'path':'combined_daily/manifest.json','first_day':manifest['first_day'],
                          'last_day':manifest['last_day'],'new_rows':len(new)})
    write_json(marker,current)
    print('receipt',len(tables),'tables',sum(x['rows'] for x in tables.values()),'rows',receipt['daily'],flush=True)


if __name__=='__main__':
    main()

