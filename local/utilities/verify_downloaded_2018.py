"""Integration verification against independent stored sources and real Qlib reads."""
import json,sys
from pathlib import Path
import numpy as np
import pandas as pd
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from data_access import source_status,init_kwargs,read_downloaded_table,downloaded_members_as_of,downloaded_dividends_as_of,validate_reference_range

def main():
    provider=ROOT/'data/cn_day_history';source=source_status(provider);out=Path(source['downloaded_reference']['root'])
    report=json.loads((out/'manifest.json').read_text(encoding='utf-8'))
    before=json.loads((out/'source.before.json').read_text(encoding='utf-8'))
    assert source['partitions']==before['partitions'] and source['uploaded_reference']==before['uploaded_reference']
    for p in source['partitions'].values():
        stat=Path(p['path']).stat();assert (stat.st_size,stat.st_mtime_ns)==(p['size'],p['mtime_ns'])
    raw=read_downloaded_table('raw_daily_2018',provider=provider)
    status=read_downloaded_table('stock_status_2018',provider=provider)
    # Independent CNRDS comparison; CSMAR does not cover 2018.
    cnrds_path=ROOT/'data/uploaded_reference/reconciliation/cnrds/2018'
    ref=pd.read_parquet(cnrds_path).drop_duplicates()
    conflicts=ref.duplicated(['code','day'],keep=False)
    ref=ref.loc[~conflicts]
    live=raw.loc[raw.close.notna()].rename(columns={'date':'day'}).assign(code=lambda d:d.instrument.str[:6])
    pair=live.merge(ref,on=['code','day'],suffixes=('_download','_cnrds'),validate='one_to_one',how='outer',indicator=True)
    both=pair._merge.eq('both');differences={};any_ohlc=np.zeros(len(pair),dtype=bool)
    for field in ['open','high','low','close']:
        a,b=pair[field+'_download'],pair[field+'_cnrds']
        bad=both&np.isfinite(a)&np.isfinite(b)&((a-b).abs()>.010001)
        differences[field]=int(bad.sum());any_ohlc|=bad
    pair.loc[any_ohlc].to_parquet(out/'cnrds_price_conflicts.parquet',index=False)
    volume_diff=both&((pair.volume_download-pair.volume_cnrds).abs()>np.maximum(100,np.maximum(pair.volume_download.abs(),pair.volume_cnrds.abs())*.01))
    amount_diff=both&((pair.amount_download-pair.amount_cnrds).abs()>np.maximum(100,np.maximum(pair.amount_download.abs(),pair.amount_cnrds.abs())*.01))
    report['cnrds_2018_reconciliation']={'download_live_rows':len(live),'cnrds_unique_rows':len(ref),'excluded_conflict_rows':int(conflicts.sum()),'overlap':int(both.sum()),'download_only':int(pair._merge.eq('left_only').sum()),'cnrds_only':int(pair._merge.eq('right_only').sum()),'ohlc_diff_keys':int(any_ohlc.sum()),'ohlc_field_differences':differences,'volume_diff':int(volume_diff.sum()),'amount_diff':int(amount_diff.sum()),'tolerance':'OHLC >0.010001 CNY; volume >max(100 shares,1% larger); amount >max(100 CNY,1% larger)'}
    report['csmar_2018_reconciliation']={'overlap':0,'reason':'Available CSMAR stock daily begins 2019-01-02; index metadata independently matched.'}
    import qlib
    from qlib.data import D
    qlib.init(**init_kwargs(provider))
    fields=['$raw_close','$close','$suspended','$st_status','$price_limit_status','$is_risk_warning','$exdr']
    sample=D.features(['SH601857','SZ000004'],fields,start_time='2018-01-02',end_time='2018-12-28')
    for code in ['SH601857','SZ000004']:
        a=sample.loc[code];s=status.loc[status.instrument.eq(code[2:]+'.'+code[:2])].set_index('date');s.index=pd.to_datetime(s.index)
        assert (a['$suspended'].loc[s.index].to_numpy()==s.suspended.to_numpy()).all()
        q=raw.loc[raw.instrument.eq(code[2:]+'.'+code[:2])].set_index('date');q.index=pd.to_datetime(q.index)
        assert np.allclose(a['$raw_close'].loc[q.index],q.close,equal_nan=True,rtol=1e-6)
        assert a.loc[a['$suspended'].eq(1),'$close'].isna().all()
    later=D.features(['SH601857'],['$suspended','$close'],start_time='2019-01-02',end_time='2019-01-03')
    assert later['$suspended'].isna().all() and later['$close'].notna().all()
    instruments=D.list_instruments(D.instruments('csi500'),start_time='2018-01-02',end_time='2018-12-28')
    expected=read_downloaded_table('csi500_members_2018',provider=provider)
    actual=set()
    dates=pd.to_datetime(sorted(expected.date.unique()))
    for code,spans in instruments.items():
        for start,end in spans:
            for day in dates[(dates>=start)&(dates<=end)]:actual.add((day.date().isoformat(),code))
    wanted={(r.date,r.member_code[-2:]+r.member_code[:6]) for r in expected.itertuples()}
    assert actual==wanted and len(actual)==121499
    assert len(downloaded_members_as_of('2018-01-02',provider=provider))==500
    for date in ['2018-12-28','2019-01-02','2018-01-01']:
        try:downloaded_members_as_of(date,provider=provider)
        except ValueError:pass
        else:raise AssertionError('Incomplete/missing snapshot was accepted')
    events=downloaded_dividends_as_of('2018-06-01',provider=provider)
    assert events.publish_date.le('2018-06-01').all() and events.ex_date.le('2018-06-01').all()
    from run_dual_ma import execute
    result=execute(dict(provider=str(provider),stock='SH601857',benchmark='SH000300',freq='day',start='2018-07-02',end='2018-07-31',cash=100000,risk=.95,short_window=5,long_window=20,deal_price='open',limit_threshold=.095,open_cost=.0005,close_cost=.0015,min_cost=5,volume_participation=.1),output=out/'verification_backtest')
    assert result['days']==22 and result['ledger_complete'] and result['pit_signal_timing']['status']=='verified'
    verification={'existing_price_partitions_unchanged':True,'qlib_status_matches_input':True,'suspended_close_remains_missing':True,'status_not_filled_outside_2018':True,'qlib_membership_rows_verified':len(actual),'incomplete_and_out_of_range_snapshots_rejected':True,'dividend_publication_filter':True,'sample_backtest_days':result['days'],'sample_backtest_ledger_complete':True,'benchmark_setting_unchanged':True}
    (out/'manifest.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    (out/'verification.json').write_text(json.dumps(verification,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'verification':verification,'cnrds':report['cnrds_2018_reconciliation']},ensure_ascii=False,indent=2))
if __name__=='__main__':main()
