"""Run the local quote, membership and fixed-strategy time-boundary audit."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import csv
import json
import sys

import numpy as np
import pandas as pd
import qlib
from qlib.data import D

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from data_access import active_provider, init_kwargs, source_status
from pit import completed_bars, fixed_strategy_timing, membership_as_of


def audit_membership(provider, status, calendar):
    root = Path(status['provider'])
    path = root / 'instruments/csi300.txt'
    sessions = calendar[calendar <= pd.Timestamp(status['auxiliary']['last_day'])]
    ranges = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        code, first, last = line.split()
        ranges.setdefault(code, []).append((pd.Timestamp(first), pd.Timestamp(last)))
    counts = np.zeros(len(sessions) + 1, dtype=int)
    overlapping_spans = 0
    for code, spans in ranges.items():
        merged = []
        for first, last in sorted(spans):
            if last < first:
                raise ValueError(f'历史成分区间逆序：{code}')
            if merged and first <= merged[-1][1]:
                previous_first, previous_last = merged[-1]
                merged[-1] = (previous_first, max(previous_last, last))
                overlapping_spans += 1
            else:
                merged.append((first, last))
        for first, last in merged:
            counts[sessions.searchsorted(first)] += 1
            counts[sessions.searchsorted(last, side='right')] -= 1

    counts = counts.cumsum()[:-1]
    for day in ('2018-06-08', '2018-06-11', '2021-06-11'):
        expected = membership_as_of(provider, day)
        actual = D.list_instruments(D.instruments('csi300'), start_time=day, end_time=day, as_list=True)
        if set(expected) != set(actual) or len(expected) != counts[sessions.get_loc(day)]:
            raise ValueError(f'Qlib 的历史成分与本地日期区间不一致：{day}')
    try:
        membership_as_of(provider, '2021-06-15')
    except ValueError:
        pass
    else:
        raise ValueError('成分查询允许超出可验证区间')
    return {'sessions': len(sessions), 'start': str(sessions[0].date()), 'end': str(sessions[-1].date()),
            'min_members': int(counts.min()), 'max_members': int(counts.max()),
            'sessions_below_300': int((counts < 300).sum()), 'source_sha256': sha256(path.read_bytes()).hexdigest(),
            'overlapping_spans_merged_for_count': overlapping_spans, 'sessions_above_300': int((counts > 300).sum()), 'effective_date_checks': 'verified', 'publication_history': 'unavailable'}


def audit_quotes():
    results = []
    for freq, start, cutoff, last, next_cutoff, next_last in (
        ('day', '2018-07-04', '2018-07-05 14:59:59', '2018-07-04', '2018-07-05 15:00:00', '2018-07-05'),
        ('1min', '2018-07-05', '2018-07-05 09:31:30', '2018-07-05 09:31', '2018-07-05 09:32:00', '2018-07-05 09:32'),
        ('5min', '2018-07-05', '2018-07-05 09:34:59', '2018-07-05 09:30', '2018-07-05 09:35:00', '2018-07-05 09:35'),
    ):
        kwargs = dict(start_time=start, freq=freq)
        fields = ['$close', '$factor', '$volume']
        early = completed_bars(['SH601857'], fields, as_of=cutoff, **kwargs)
        late = completed_bars(['SH601857'], fields, as_of=next_cutoff, **kwargs)
        assert early.index.get_level_values('datetime').max() == pd.Timestamp(last)
        assert late.index.get_level_values('datetime').max() == pd.Timestamp(next_last)
        pd.testing.assert_frame_equal(early, late.loc[early.index])
        results.append({'frequency': freq, 'as_of': cutoff, 'last_bar': last, 'next_bar': next_last})
    return results


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--run-backtest', action='store_true', help='Run real day, 1-minute and 5-minute samples in the audit directory')
    args = parser.parse_args()
    provider = active_provider()
    status = source_status(provider)
    out = ROOT / 'audits' / f"pit_{status['catalog_id']}"
    out.mkdir(exist_ok=True)
    qlib.init(**init_kwargs(provider))
    calendar = pd.DatetimeIndex(D.calendar(freq='day'))
    print('checking historical membership', flush=True)
    membership = audit_membership(provider, status, calendar)
    print('checking as-of bars', flush=True)
    bars = audit_quotes()
    conflicts = status['quality_repairs']['factor_conflicts']
    for code, dates in conflicts.items():
        day = completed_bars([code], ['$close', '$tradable'], start_time=min(dates),
                             as_of=max(dates) + ' 15:00', freq='day').droplevel('instrument').loc[pd.to_datetime(dates)]
        assert day['$close'].isna().all() and day['$tradable'].eq(0).all()
    prior = ROOT / 'audits' / f"minute_quality_{status['catalog_id']}_v2"
    timing = {}
    for freq in ('day', '1min', '5min'):
        if not (prior / freq / 'signals.csv').exists(): continue
        with (prior / freq / 'signals.csv').open(encoding='utf-8-sig', newline='') as file:
            signals = list(csv.DictReader(file))
        trades = json.loads((prior / freq / 'trades.json').read_text(encoding='utf-8'))
        timing[freq] = fixed_strategy_timing(signals, trades, calendar)
        assert timing[freq]['status'] == 'verified'
    report = {'status': 'partial', 'catalog_id': status['catalog_id'], 'quality_version': status['quality_version'],
              'as_of_queries': bars, 'historical_membership': membership,
              'quarantined_factor_conflicts': sum(map(len, conflicts.values())), 'fixed_strategy_sample': timing,
              'unverified': ['vendor_publication_and_revision_history', 'corporate_action_factor_effective_history',
                             'authoritative_universe_and_trade_status', 'intrabar_open_and_full_bar_liquidity']}
    if args.run_backtest:
        from run_dual_ma import execute
        report['new_backtests'] = {}
        for freq in ('day', '1min', '5min'):
            settings = dict(provider=provider, stock='SH601857', benchmark='SH000300', freq=freq,
                            start='2018-07-02', end='2018-07-31', cash=100000, risk=.95,
                            short_window=5, long_window=20, deal_price='open', limit_threshold=.095,
                            open_cost=.0005, close_cost=.0015, min_cost=5, volume_participation=.1)
            summary = execute(settings, output=out / ('sample_' + freq))
            result = summary['pit_signal_timing']
            assert result['status'] == 'verified' and result['fills_total'] > 0
            report['new_backtests'][freq] = result

    path = out / 'report.json'
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)
    print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()



