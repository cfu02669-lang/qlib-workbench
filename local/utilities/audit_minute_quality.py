"""Audit every indexed minute partition and reconcile it with the local daily files."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse
import json
import sqlite3
import sys
import time

import numpy as np
import pyarrow as pa
import pyarrow.csv as csv
import pyarrow.parquet as pq
from filelock import FileLock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from data_access import validate_catalog

PRICE = ['开盘价（元）', '最高价（元）', '最低价（元）', '收盘价（元）']
NUMERIC = PRICE + ['成交量', '成交额', '复权因子']
DAILY_NUMERIC = PRICE + ['成交量（手）', '成交额（万元）', '复权因子']
RULESET = '2'
DETAIL = {
    1: 'invalid_price_or_ohlc',
    2: 'invalid_volume',
    4: 'invalid_amount',
    8: 'invalid_factor',
    16: 'zero_volume_nonzero_amount',
    32: 'vwap_outside_price_range',
    64: 'duplicate_key',
    128: 'conflicting_key',
    256: 'irregular_session',
    512: 'intraday_factor_conflict',
    1024: 'regular_minutes_missing',
    2048: 'daily_reference_missing',
    4096: 'daily_reference_invalid',
    8192: 'daily_ohlc_diff',
    16384: 'daily_factor_diff',
    32768: 'daily_volume_diff',
    65536: 'daily_without_minutes',
    131072: 'no_positive_regular_volume',
    262144: 'misordered_source',
    524288: 'daily_amount_diff',
}
CODE_TYPE = pa.dictionary(pa.int32(), pa.string())
MINUTE_TYPES = {'证券代码': CODE_TYPE, '分钟时间': pa.timestamp('s'), **dict.fromkeys(NUMERIC, pa.float64())}
DAILY_TYPES = {'股票代码': pa.string(), **dict.fromkeys(DAILY_NUMERIC, pa.float64())}
DAILY_READ = csv.ReadOptions(use_threads=False)
DAILY_CONVERT = csv.ConvertOptions(column_types=DAILY_TYPES, include_columns=list(DAILY_TYPES))
MINUTE_CONVERT = csv.ConvertOptions(column_types=MINUTE_TYPES, include_columns=list(MINUTE_TYPES))


def write_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def session(clock):
    return ((clock >= 570) & (clock <= 690)) | ((clock >= 780) & (clock <= 900))


def read_daily(path):
    if path is None:
        return {}, Counter()
    table = csv.read_csv(path, read_options=DAILY_READ, convert_options=DAILY_CONVERT)
    values = np.column_stack([table[name].to_numpy() for name in DAILY_NUMERIC])
    o, h, l, c, v, a, f = values.T
    valid = np.isfinite(values).all(axis=1) & (l > 0) & (o >= l) & (o <= h) & (c >= l) & (c <= h) & (v >= 0) & (a >= 0) & (f > 0)
    records = {}
    duplicate = 0
    for code, row, ok in zip(table['股票代码'].to_pylist(), values, valid):
        if code in records:
            duplicate += 1
            records[code] = None
        else:
            records[code] = row if ok else None
    return records, Counter(daily_reference_rows=len(values), daily_reference_bad_rows=int((~valid).sum()), daily_reference_duplicate_rows=duplicate)


def scan_day(item, source, daily_files, out):
    relative, day, size, mtime, expected_rows = item
    path = source / relative
    saved = out / 'days' / f'{day}.json'
    reference = daily_files.get(day.replace('-', ''))
    reference_stat = reference.stat() if reference else None
    signature = [size, mtime, str(reference or ''), reference_stat.st_size if reference else None, reference_stat.st_mtime_ns if reference else None]
    if saved.exists():
        previous = json.loads(saved.read_text(encoding='utf-8'))
        if previous['signature'] == signature:
            return previous
    stat = path.stat()
    if (stat.st_size, stat.st_mtime_ns) != (size, mtime):
        raise ValueError(f'源文件在扫描中发生变动：{path}')
    table = csv.read_csv(path, convert_options=MINUTE_CONVERT).combine_chunks()
    if len(table) != expected_rows:
        raise ValueError(f'源文件行数与索引不一致：{path}')
    symbols = table['证券代码'].chunk(0)
    codes = np.asarray(symbols.dictionary.to_pylist())
    ids = symbols.indices.to_numpy(zero_copy_only=False)
    if not np.issubdtype(ids.dtype, np.integer):
        raise ValueError(f'证券代码为空：{path}')
    timestamps = table['分钟时间'].to_numpy().view('int64')
    midnight = np.datetime64(day, 's').astype('int64')
    delta = timestamps - midnight
    if ((delta < 0) | (delta >= 86400) | (delta % 60 != 0)).any():
        raise ValueError(f'时间戳越界或非整分钟：{path}')
    clock = (delta // 60).astype(np.int16)
    arrays = [table[name].to_numpy() for name in NUMERIC]
    starts = np.r_[0, np.flatnonzero(ids[1:] != ids[:-1]) + 1]
    misordered = np.unique(np.r_[ids[1:][(ids[1:] == ids[:-1]) & (clock[1:] < clock[:-1])],
                                 np.flatnonzero(np.bincount(ids[starts], minlength=len(codes)) > 1)])
    if len(misordered):
        order = np.lexsort((clock, ids))
        ids, clock = ids[order], clock[order]
        arrays = [x[order] for x in arrays]
        starts = np.r_[0, np.flatnonzero(ids[1:] != ids[:-1]) + 1]
    del table
    o, h, l, c, v, a, f = arrays
    same = (ids[1:] == ids[:-1]) & (clock[1:] == clock[:-1])
    exact = same.copy()
    if same.any():
        for col in arrays:
            exact &= (col[1:] == col[:-1]) | (np.isnan(col[1:]) & np.isnan(col[:-1]))
    duplicate = np.r_[False, same]
    conflict = np.zeros(len(ids), dtype=bool)
    if (same & ~exact).any():
        conflict_keys = (ids.astype(np.int64) * 1440 + clock)[1:][same & ~exact]
        conflict = np.isin(ids.astype(np.int64) * 1440 + clock, conflict_keys)
    in_session = session(clock)
    regular = ((clock > 570) & (clock <= 690)) | ((clock > 780) & (clock <= 900))
    known_after_hours = (clock >= 901) & (clock <= 930)
    outside = ~in_session & ~known_after_hours
    price_ok = np.isfinite(o) & np.isfinite(h) & np.isfinite(l) & np.isfinite(c) & (l > 0) & (o >= l) & (o <= h) & (c >= l) & (c <= h)
    volume_ok = np.isfinite(v) & (v >= 0)
    amount_ok = np.isfinite(a) & (a >= 0)
    factor_ok = np.isfinite(f) & (f > 0)
    turnover_conflict = (v == 0) & (a > 0)
    vwap_bad = (v > 0) & amount_ok & price_ok & ((a < l * v * .98) | (a > h * v * 1.02))
    total = Counter(rows=len(ids), stock_days=len(starts), duplicate_rows=int(duplicate.sum()),
                    adjacent_identical_duplicate_rows=int(exact.sum()), conflicting_keys=int((conflict & ~duplicate).sum()),
                    after_hours_rows=int(known_after_hours.sum()), zero_volume_rows=int((v == 0).sum()))
    flags = np.zeros(len(ids), dtype=np.uint32)
    checks = [(1, ~price_ok), (2, ~volume_ok), (4, ~amount_ok), (8, ~factor_ok), (16, turnover_conflict),
              (32, vwap_bad), (64, duplicate), (128, conflict & ~duplicate), (256, outside)]
    for flag, mask in checks:
        total[DETAIL[flag] + '_rows'] = int(mask.sum())
        flags[mask] |= flag
    critical = ~price_ok | ~volume_ok | ~factor_ok | turnover_conflict | conflict
    total['regular_quarantinable_positive_or_unknown_rows'] = int((in_session & ~duplicate & critical & ((v > 0) | ~volume_ok | turnover_conflict | conflict)).sum())
    group_flags = np.bitwise_or.reduceat(flags, starts)
    usable = in_session & ~duplicate & ~conflict & price_ok & volume_ok & factor_ok & ~turnover_conflict
    n_regular = np.add.reduceat((regular & ~duplicate).astype(np.int16), starts)
    missing = 240 - n_regular
    total['regular_minutes_missing_within_observed_stock_days'] = int(missing.sum())
    group_flags[missing > 0] |= 1024
    factor_min = np.minimum.reduceat(np.where(in_session & factor_ok, f, np.inf), starts)
    factor_max = np.maximum.reduceat(np.where(in_session & factor_ok, f, -np.inf), starts)
    mixed_factor = factor_min < factor_max
    group_flags[mixed_factor] |= 512
    positive = usable & (v > 0)
    group_flags[~np.logical_or.reduceat(positive, starts)] |= 131072
    group_flags[np.isin(ids[starts], misordered)] |= 262144

    daily, daily_counts = read_daily(reference)
    total.update(daily_counts)
    total['daily_reference_files'] = int(reference is not None)
    unique = ~duplicate
    row = np.arange(len(ids))
    first = np.minimum.reduceat(np.where(usable, row, len(ids)), starts)
    last = np.maximum.reduceat(np.where(usable, row, -1), starts)
    daily_ohlc = np.column_stack([o[np.minimum(first, len(ids)-1)],
        np.maximum.reduceat(np.where(usable, h, -np.inf), starts),
        np.minimum.reduceat(np.where(usable, l, np.inf), starts), c[np.maximum(last, 0)]])
    volume = np.add.reduceat(np.where(usable, v, 0), starts)
    amount = np.add.reduceat(np.where(usable & amount_ok, a, 0), starts)
    full_volume = np.add.reduceat(np.where((in_session | known_after_hours) & unique & volume_ok & ~conflict, v, 0), starts)
    full_amount = np.add.reduceat(np.where((in_session | known_after_hours) & unique & amount_ok & ~conflict, a, 0), starts)
    names = codes[ids[starts]].tolist()
    candidate_counts = Counter(x[:6] for x in names)
    total['daily_matched_stock_days'] = 0
    for i, symbol in enumerate(names):
        short = symbol[:6]
        if short not in daily:
            group_flags[i] |= 2048
            continue
        ref = daily[short]
        if ref is None or candidate_counts[short] > 1:
            group_flags[i] |= 4096
            continue
        total['daily_matched_stock_days'] += 1
        if last[i] >= 0 and np.max(np.abs(daily_ohlc[i] - ref[:4])) > .01001:
            group_flags[i] |= 8192
        if factor_min[i] != np.inf and abs(factor_min[i] - ref[6]) > max(1e-8, abs(ref[6]) * 1e-6):
            group_flags[i] |= 16384
        expected_volume = ref[4] * 100
        if min(abs(volume[i] - expected_volume), abs(full_volume[i] - expected_volume)) > max(100, expected_volume * .01):
            group_flags[i] |= 32768
        expected_amount = ref[5] * 10000
        if min(abs(amount[i] - expected_amount), abs(full_amount[i] - expected_amount)) > max(100, expected_amount * .01):
            group_flags[i] |= 524288
    without = sorted(code for code, ref in daily.items() if code not in candidate_counts and ref is not None and ref[4] > 0)
    total['daily_without_minutes_stock_days'] = len(without)
    for flag, label in DETAIL.items():
        if flag != 65536:
            total[label + '_stock_days'] = int(np.count_nonzero(group_flags & flag))
    affected = group_flags != 0
    details = out / 'exceptions' / f'{day}.parquet'
    temp = details.with_suffix('.tmp')
    pq.write_table(pa.table({'symbol': [name for name, keep in zip(names, affected) if keep] + without,
                             'flags': pa.array(np.r_[group_flags[affected], np.full(len(without), 65536, np.uint32)]),
                             'missing_regular_minutes': pa.array(np.r_[missing[affected], np.full(len(without), 240, np.int16)])}), temp)
    temp.replace(details)
    result = {'day': day, 'signature': signature, 'bytes': size, 'counts': dict(total)}
    write_json(saved, result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', type=Path, default=ROOT / 'data/cn_1min_history')
    parser.add_argument('--daily', type=Path, required=True)
    parser.add_argument('--date', action='append', help='Only audit these dates and do not publish full summary')
    args = parser.parse_args()
    root = args.dataset.resolve()
    manifest = json.loads((root / 'source.json').read_text(encoding='utf-8'))
    out = root / 'audit' / (manifest['catalog_id'] + '-v' + RULESET)
    for directory in ['days', 'exceptions']:
        (out / directory).mkdir(parents=True, exist_ok=True)
    pa.set_cpu_count(8)
    pa.set_io_thread_count(4)
    with FileLock(str(out / 'scan.lock'), timeout=0):
        validate_catalog(root, manifest)
        with sqlite3.connect(f'file:{(root / "catalog.sqlite").as_posix()}?mode=ro', uri=True) as con:
            items = con.execute('SELECT path,day,size,mtime_ns,rows FROM sources ORDER BY day').fetchall()
        if args.date:
            items = [item for item in items if item[1] in args.date]
        daily = {file.name[:8]: file for directory in args.daily.iterdir() if directory.is_dir() and directory.name.isdigit() for file in directory.glob('*.csv')}
        totals = Counter()
        years = defaultdict(Counter)
        processed_bytes = 0
        started = time.monotonic()
        source = Path(manifest['source_root'])
        write_json(out / 'legend.json', DETAIL)
        with ThreadPoolExecutor(max_workers=4) as pool:
            for done, result in enumerate(pool.map(lambda item: scan_day(item, source, daily, out), items), 1):
                totals.update(result['counts'])
                years[result['day'][:4]].update(result['counts'])
                processed_bytes += result['bytes']
                if done % 20 == 0 or done == len(items):
                    progress = {'files_done': done, 'files_total': len(items), 'bytes_done': processed_bytes, 'last_date': result['day'],
                                'seconds': round(time.monotonic() - started, 1), 'counts': dict(totals)}
                    write_json(out / 'progress.json', progress)
                    print(done, '/', len(items), result['day'], f"{processed_bytes/1e9:.1f} GB", f"{progress['seconds']:.1f} s", flush=True)
        if not args.date:
            validate_catalog(root, manifest)
            if totals['rows'] != manifest['source_rows']:
                raise ValueError('扫描行数与分钟索引不一致')
            write_json(out / 'summary.json', {'catalog_id': manifest['catalog_id'], 'ruleset': RULESET, 'files': len(items),
                                            'daily_reference_root': str(args.daily.resolve()), 'counts': totals, 'by_year': years})


if __name__ == '__main__':
    main()


