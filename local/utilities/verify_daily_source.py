"""Verify the independent daily source before retiring minute storage."""
from pathlib import Path
import json
import sys
from unittest.mock import patch

import numpy as np
import pandas as pd
import qlib
from qlib.data import D

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from data_access import init_kwargs,active_provider,source_status,read_integrated_daily
from run_dual_ma import execute


def main():
    provider=active_provider()
    source=source_status(provider)
    assert source['frequencies']==['day'] and source['feature_provider']['class']=='DailyFeatureProvider'
    qlib.init(**init_kwargs(provider))
    # Any accidental access to the old minute loader fails this verification.
    with patch('minute_source.IndexedMinuteFeatureProvider._raw_year',side_effect=AssertionError('minute access')):
        fields=['$raw_open','$raw_high','$raw_low','$raw_close','$raw_volume','$factor','$close','$volume']
        frame=D.features(['SH601857'],fields,start_time='2018-07-02',end_time='2018-07-31')
        assert len(frame)==22 and frame['$close'].notna().all()
        np.testing.assert_allclose(frame['$close'],frame['$raw_close']*frame['$factor'],rtol=1e-6)
        raw=read_integrated_daily('2018-07-02','2018-07-31',codes=['601857'])
        expected=raw.set_index(pd.to_datetime(raw.day))
        actual=frame.droplevel('instrument')
        for a,b in [('open','$raw_open'),('high','$raw_high'),('low','$raw_low'),('close','$raw_close'),('volume','$raw_volume')]:
            np.testing.assert_allclose(actual[b],expected[a].reindex(actual.index),rtol=1e-6)
        latest=D.features(['SZ000001','SH000300','SH000852'],['$close'],
                          start_time='2026-09-29',end_time='2026-09-30')
        assert len(latest)==6 and latest['$close'].notna().all()
        settings=dict(provider=provider,stock='SH601857',benchmark='SH000300',freq='day',
                      start='2018-07-02',end='2018-07-31',cash=100000,risk=.95,
                      short_window=5,long_window=20,deal_price='open',limit_threshold=.095,
                      open_cost=.0005,close_cost=.0015,min_cost=5,volume_participation=.1)
        out=ROOT/'audits/minute_retirement_20261107'
        out.mkdir(exist_ok=True)
        summary=execute(settings,output=out/'daily_backtest')
        assert summary['ledger_complete'] and summary['days']==22
        trades=json.loads((out/'daily_backtest/trades.json').read_text(encoding='utf-8'))
        assert len(trades)>0 and summary['pit_signal_timing']['status']=='verified'
        try:
            execute({**settings,'freq':'1min'},output=out/'should_not_exist')
        except ValueError as exc:
            assert '日线' in str(exc)
        else:
            raise AssertionError('Minute execution was not rejected')
    report={'provider':provider,'query_days':len(frame),'source_matches_independent_daily':True,
            'minute_loader_unused':True,'latest_stock_and_benchmarks':True,
            'backtest_days':summary['days'],'filled_orders':len(trades),'minute_execution_rejected':True,
            'raw_reference_last_day':source['raw_reference_last_day'],'adjusted_last_day':source['last_day']}
    (out/'daily_verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(report,flush=True)


if __name__=='__main__':
    main()

