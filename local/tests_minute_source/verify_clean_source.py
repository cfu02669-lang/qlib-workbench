"""Integration checks for the live cleaned Qlib minute source."""
from pathlib import Path
import json
import os
import sys

import numpy as np
import pandas as pd
import qlib
from qlib.data import D

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
os.environ.update(MLFLOW_ALLOW_FILE_STORE='true', MLFLOW_DISABLE_AGENT_HINT='1',
                  GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='safe.directory', GIT_CONFIG_VALUE_0=str(ROOT.parent))

from data_access import active_provider, init_kwargs, source_status, validate_reference_range
from minute_source import QUALITY_VERSION, NO_TRADES, BAD_PRICE, BAD_FACTOR, BAD_OHLC
from run_dual_ma import execute


def verify_quotes(provider):
    qlib.init(**init_kwargs(provider))
    results = {}
    for freq in ('1min', '5min', 'day'):
        dates = ('2018-01-02', '2018-01-03' if freq == 'day' else '2018-01-03 23:59:59')
        fields = ['$raw_close', '$close', '$factor', '$raw_volume', '$volume', '$tradable', '$quality']
        frame = D.features(['SZ000001'], fields, start_time=dates[0], end_time=dates[1], freq=freq)
        good = frame.loc[frame['$close'].notna()]
        assert len(good) == {'1min': 482, '5min': 98, 'day': 2}[freq]
        np.testing.assert_allclose(good['$close'], good['$raw_close'] * good['$factor'], rtol=1e-6)
        np.testing.assert_allclose(good['$volume'], good['$raw_volume'] / good['$factor'], rtol=1e-6)
        if freq != 'day':
            auction = good.index.get_level_values('datetime').strftime('%H:%M') == '09:30'
            assert good.loc[auction, '$tradable'].eq(0).all()
        results[freq] = {'valid_close': len(good), 'tradable': int(good['$tradable'].sum())}
    fields = ['$close', '$quality', '$tradable']
    quarantined = D.features(['SH600515'], fields, start_time='2009-10-14', end_time='2009-10-14 23:59:59', freq='1min')
    bad_price = ((quarantined['$quality'].fillna(0).astype(int) & (BAD_PRICE | BAD_FACTOR | BAD_OHLC)) != 0)
    assert bad_price.any(), 'Known raw quality exception was not found'
    assert quarantined.loc[bad_price, '$close'].isna().all()
    assert quarantined.loc[bad_price, '$tradable'].eq(0).all()
    day = D.features(['SH600515'], fields, start_time='2009-10-14', end_time='2009-10-14', freq='day').iloc[0]
    assert pd.isna(day['$close']) and day['$tradable'] == 0
    no_trade = D.features(['SZ000787'], fields, start_time='2009-01-05', end_time='2009-01-05', freq='day').iloc[0]
    assert pd.isna(no_trade['$close']) and no_trade['$tradable'] == 0
    assert int(no_trade['$quality']) & NO_TRADES

    # Chinese A shares in the source remain queryable beyond auxiliary benchmark coverage.
    latest = D.features(['SZ000001'], ['$close'], start_time='2026-09-30', end_time='2026-09-30', freq='day')
    assert latest['$close'].notna().all() and len(latest) == 1
    try:
        validate_reference_range(provider, '2026-09-30', market='csi300',benchmark='SH000300')
    except ValueError:
        pass
    else:
        raise AssertionError('Reference range did not reject out-of-range benchmark')
    return {'normal_queries': results, 'known_invalid_minutes_masked': int(bad_price.sum()),
            'affected_daily_bar_masked': True, 'latest_stock_date': '2026-09-30', 'benchmark_guard': True}


def verify_backtests(provider, out):
    results = {}
    for freq in ('day', '5min', '1min'):
        settings = dict(provider=provider, stock='SH601857', benchmark='SH000300', freq=freq,
                        start='2018-07-02', end='2018-07-31', cash=100000, risk=.95,
                        short_window=5, long_window=20, deal_price='open', limit_threshold=.095,
                        open_cost=.0005, close_cost=.0015, min_cost=5, volume_participation=.1)
        report = execute(settings, output=out / freq)
        trades = json.loads((out / freq / 'trades.json').read_text(encoding='utf-8'))
        assert report['ledger_complete'] and trades, freq
        results[freq] = {'days': report['days'], 'fills': len(trades), 'ledger_complete': True}
    return results


def verify_ml(provider, out):
    from qlib.contrib.data.handler import Alpha158
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.data.dataset import DatasetH
    from qlib.workflow import R

    qlib.init(**init_kwargs(provider))
    handler = Alpha158(instruments=['SZ000001', 'SZ000002', 'SH600000', 'SH600036', 'SH600519'],
                       start_time='2013-12-02', end_time='2014-03-28',
                       fit_start_time='2013-12-02', fit_end_time='2014-01-15')
    dataset = DatasetH(handler, segments={'train': ('2013-12-02', '2014-01-15'),
                                         'valid': ('2014-01-16', '2014-02-14'),
                                         'test': ('2014-02-17', '2014-03-28')})
    train = dataset.prepare('train', col_set=['feature', 'label'], data_key='learn')
    assert train['feature'].shape[1] == 158 and len(train) > 100
    model = LGBModel(loss='mse', num_leaves=7, max_depth=3, num_threads=2, min_data_in_leaf=5, learning_rate=.1)
    with R.start(experiment_name='minute_quality_verification', uri=(out / 'mlruns').as_uri()):
        model.fit(dataset, num_boost_round=10, early_stopping_rounds=3, verbose_eval=False)
        predictions = model.predict(dataset)
    assert len(predictions) and np.isfinite(predictions).all()
    return {'feature_count': 158, 'training_rows': len(train), 'prediction_rows': len(predictions)}


def main():
    provider = active_provider()
    manifest = source_status(provider)
    out = ROOT / 'audits' / f"minute_quality_{manifest['catalog_id']}_v{QUALITY_VERSION}"
    out.mkdir(parents=True, exist_ok=True)
    results = {'catalog_id': manifest['catalog_id'], 'quality_version': QUALITY_VERSION}
    for label, check in [('quotes', lambda: verify_quotes(provider)),
                         ('backtests', lambda: verify_backtests(provider, out)),
                         ('alpha158_lightgbm', lambda: verify_ml(provider, out))]:
        results[label] = check()
        print(label, results[label], flush=True)
    (out / 'verification.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()



