"""Publish the verified uploaded index series to the existing minute provider."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import qlib
from filelock import FileLock
from qlib.data import D

from ingest_uploaded_reference import OUT, ROOT, write_json

import sys
sys.path.insert(0,str(ROOT))
from data_access import init_kwargs, validate_reference_range


def main():
    root=ROOT/'data/cn_1min_history'
    marker=root/'source.json'
    reference=OUT/'qlib_reference/reference_comparison.json'
    report=json.loads(reference.read_text(encoding='utf-8'))
    with FileLock(str(root/'upload_publish.lock'),timeout=0):
        original=json.loads(marker.read_text(encoding='utf-8'))
        if report['catalog_id'] != original['catalog_id']:
            raise ValueError('指数对账报告对应其他股票日历版本')
        indexes={k:v for k,v in report['indices'].items() if v['status']=='ready'}
        backup=root/f"source.before_upload_{report['release']}.json"
        if not backup.exists():
            write_json(backup,original)
        source={**original,'uploaded_reference':{
            'root':str(OUT),'release':report['release'],'indices':indexes,
            'report':str(reference.relative_to(OUT)), 'archive_catalog':'catalog.sqlite',
            'membership':report['membership'],
            'scope':'supplemental daily reference; stock minute feed unchanged',
        }}
        write_json(marker,source)
        try:
            qlib.init(**init_kwargs(root))
            quotes=D.features(list(indexes),['$close'],start_time='2026-09-29',end_time='2026-09-30')
            assert len(quotes)==len(indexes)*2 and np.isfinite(quotes['$close']).all()
            old=D.features(['SH000300'],['$close'],start_time='2018-01-02',end_time='2018-01-05')
            assert len(old)==4 and np.isfinite(old['$close']).all()
            assert D.features(['SH000300'],['$close'],start_time='2026-09-29 09:31:00',end_time='2026-09-29 09:35:00',freq='1min')['$close'].isna().all()
            validate_reference_range(root,'2026-09-29',benchmark='SH000300',start='2026-09-01')
            try:
                validate_reference_range(root,'2026-09-29',market='csi300',benchmark='SH000300')
            except ValueError:
                pass
            else:
                raise AssertionError('Historical CSI300 membership limit was bypassed')
        except BaseException:
            write_json(marker,original)
            raise
        write_json(OUT/'qlib_reference'/'verification.json',{
            'release':report['release'], 'latest_quote_rows':len(quotes),'legacy_overlap_retained':True,
            'index_minute_not_synthesized':True,'csi300_membership_guard':True})
        print('active release',report['release'],len(indexes),'benchmarks',flush=True)


if __name__=='__main__':
    main()

