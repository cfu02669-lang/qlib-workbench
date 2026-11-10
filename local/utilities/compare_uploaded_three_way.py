"""Compare existing daily, CSMAR and CNRDS on the same stock-session keys."""
from collections import Counter
import numpy as np
import pandas as pd
from filelock import FileLock

from compare_uploaded_daily import KEY, PRICE, VALUES, WORK, dedup
from ingest_uploaded_reference import write_json

SOURCES = ('existing', 'csmar', 'cnrds')
PAIRS = ((0, 1), (0, 2), (1, 2))
PATTERNS = {
    0: 'all_agree',
    1: 'cnrds_vs_existing_only',
    2: 'csmar_vs_existing_only',
    3: 'only_csmar_cnrds_agree',
    4: 'csmar_vs_cnrds_only',
    5: 'only_existing_cnrds_agree',
    6: 'only_existing_csmar_agree',
    7: 'none_agree',
}
# Disagreement bits: existing-CSMAR=1, existing-CNRDS=2, CSMAR-CNRDS=4.
PATTERNS[1] = 'only_existing_csmar_disagree'
PATTERNS[2] = 'only_existing_cnrds_disagree'
PATTERNS[4] = 'only_csmar_cnrds_disagree'


def clean_cnrds(frame):
    unique = frame.drop_duplicates()
    conflicting = unique.duplicated(KEY, keep=False)
    detail = unique.loc[conflicting]
    distinct_quote = detail.drop(columns='factor').drop_duplicates()
    resolved = distinct_quote.loc[~distinct_quote.duplicated(KEY, keep=False)].assign(factor=np.nan)
    n_conflicted = len(detail[KEY].drop_duplicates())
    valid = pd.concat([unique.loc[~conflicting], resolved], ignore_index=True)
    return valid, len(resolved), n_conflicted - len(resolved)


def compare(values, kind):
    ready = np.isfinite(values).all(axis=(0, 2))
    ready &= (values >= 0).all(axis=(0, 2)) if kind in ('volume', 'amount') else (values > 0).all(axis=(0, 2))
    bits = np.zeros(len(ready), dtype=np.uint8)
    for i, (a, b) in enumerate(PAIRS):
        size = np.maximum(np.abs(values[a]), np.abs(values[b]))
        threshold = {'ohlc': .010001, 'volume': np.maximum(100, size*.01),
                     'amount': np.maximum(100, size*.01), 'factor_step': size*.001}[kind]
        differs = (np.abs(values[a]-values[b]) > threshold).any(axis=1)
        bits |= (differs & ready).astype(np.uint8) * (1 << i)
    result = Counter(comparable=int(ready.sum()), unavailable=int((~ready).sum()))
    for i, label in PATTERNS.items():
        result[label] = int((ready & (bits == i)).sum())
    for i, (a, b) in enumerate(PAIRS):
        result[SOURCES[a] + '_vs_' + SOURCES[b]] = int((ready & ((bits & (1 << i)) != 0)).sum())
    return result, np.where(ready, bits, -1).astype(np.int8)


def run():
    out = WORK/'three_way'
    out.mkdir(exist_ok=True)
    start, end = '2019-01-02', '2026-06-30'
    annual = {}
    total = Counter()
    totals = {name: Counter() for name in ('ohlc', 'volume', 'amount', 'factor_step')}
    tail = None
    prev_session = None
    with FileLock(str(out/'compare.lock'), timeout=0):
        for year in range(int(start[:4]), int(end[:4])+1):
            year = str(year)
            old = pd.read_parquet(WORK/'old'/f'{year}.parquet')
            old['volume'] *= 100
            old['amount'] *= 10000
            frames = [old, pd.read_parquet(WORK/'csmar'/year), pd.read_parquet(WORK/'cnrds'/year)]
            frames = [f.loc[f.day.between(start, end)] for f in frames]
            frames[0], _, _ = dedup(frames[0])
            frames[1], _, _ = dedup(frames[1])
            frames[2], resolved, excluded = clean_cnrds(frames[2])
            days = sorted(frames[0].day.unique())
            coverage = Counter(cnrds_factor_only_conflicts_retained=resolved, cnrds_quote_conflicts_excluded=excluded)
            keys = pd.MultiIndex.from_frame(frames[0][KEY])
            a = keys.isin(pd.MultiIndex.from_frame(frames[1][KEY]))
            b = keys.isin(pd.MultiIndex.from_frame(frames[2][KEY]))
            coverage.update(three_way=int((a & b).sum()), existing_without_csmar=int((~a).sum()),
                            existing_without_cnrds=int((~b).sum()), existing_without_either=int((~a & ~b).sum()))
            base = frames[0].loc[a & b]
            merged = base.rename(columns={k:k+'_existing' for k in VALUES})
            for name, frame in zip(SOURCES[1:], frames[1:]):
                merged = merged.merge(frame.rename(columns={k:k+'_'+name for k in VALUES}),
                                      on=KEY, how='inner', validate='one_to_one')
            assert len(merged) == coverage['three_way']
            merged = merged.sort_values(KEY).reset_index(drop=True)
            previous = merged.groupby('code', sort=False)[['day', *['factor_'+k for k in SOURCES]]].shift(1)
            if tail is not None:
                first = previous.day.isna()
                for k in previous:
                    previous.loc[first,k] = merged.loc[first,'code'].map(tail[k])
            sessions = dict(zip(days[1:],days))
            if prev_session is not None and days:
                sessions[days[0]] = prev_session
            adjacent = previous.day.eq(merged.day.map(sessions))
            for source in SOURCES:
                k = 'factor_'+source
                merged['factor_step_'+source] = (merged[k]/previous[k]).where(adjacent & merged[k].gt(0) & previous[k].gt(0))
            fields = {'ohlc': PRICE, 'volume':['volume'], 'amount':['amount'], 'factor_step':['factor_step']}
            stats = {}
            for kind, columns in fields.items():
                values = np.stack([merged[[c+'_'+s for c in columns]].to_numpy(dtype=float) for s in SOURCES])
                stats[kind], merged[kind+'_pattern'] = compare(values,kind)
                totals[kind].update(stats[kind])
            flagged = merged[[kind+'_pattern' for kind in fields]].gt(0).any(axis=1)
            merged.loc[flagged].to_parquet(out/f'{year}_differences.parquet', index=False, compression='zstd')
            tail = merged.drop_duplicates('code',keep='last').set_index('code')[previous.columns]
            if days:
                prev_session = days[-1]
            total.update(coverage)
            annual[year] = {'coverage':dict(coverage), **stats}
            print(year,len(merged),stats['ohlc']['all_agree'],stats['ohlc']['only_existing_csmar_agree'],flush=True)
        report = {'start':start,'end':end,'sources':list(SOURCES),'coverage':dict(total),'comparison':totals,'years':annual,
                  'pair_bits':{'1':'existing/csmar','2':'existing/cnrds','4':'csmar/cnrds'},
                  'tolerance':{'ohlc_yuan':.01,'volume_shares':'max(100, 1% of larger)',
                               'amount_yuan':'max(100, 1% of larger)','factor_step_relative':.001},
                  'note':'Factor levels are not compared. Factor-only conflicting keys retain identical unadjusted values and leave the disputed factor missing.'}
        write_json(out/'summary.json',report)
        print(report['coverage'],report['comparison'],flush=True)


if __name__ == '__main__':
    run()


