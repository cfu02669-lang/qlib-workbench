"""Recover coarser bars for the confirmed Shenzhen minute gaps from local references."""
from pathlib import Path
import json
import uuid

import numpy as np
import pandas as pd
import pyarrow.csv as csv

from audit_minute_quality import ROOT, RULESET, MINUTE_CONVERT, read_daily, write_json

# Time labels from the source files, including both endpoints.
GAPS = {'2015-03-05': '14:31', '2015-04-28': '14:55', '2015-07-01': '14:54', '2016-01-22': '14:59'}
FIELDS = ['raw_open', 'raw_high', 'raw_low', 'raw_close', 'raw_volume', 'raw_amount', 'factor']


def read_quotes(path, day):
    frame = csv.read_csv(path, convert_options=MINUTE_CONVERT).to_pandas()
    frame.columns = ['symbol', 'datetime', *FIELDS]
    frame = frame.loc[frame.symbol.str.endswith('.SZ')].copy()
    frame['symbol'] = frame.symbol.astype(str).str[:6].radd('SZ')
    if not frame.datetime.dt.normalize().eq(pd.Timestamp(day)).all():
        raise ValueError(f'Unexpected trading date: {path}')
    return frame


def valid(rows):
    o, h, l, c, v, a, f = rows[FIELDS].to_numpy().T
    return (np.isfinite(rows[FIELDS].to_numpy()).all() and np.all(
        (l > 0) & (l <= o) & (o <= h) & (l <= c) & (c <= h) & (v >= 0) & (a >= 0) & (f > 0)
        & ((v > 0) | (a == 0))))


def main():
    base = ROOT.parents[1] / '历史数据'
    source = base / 'A股分钟行情'
    daily_root = base / '每日日线' / '按交易日'
    root = ROOT / 'data/cn_1min_history'
    manifest = json.loads((root / 'source.json').read_text(encoding='utf-8'))
    plans = Path('audit') / (manifest['catalog_id'] + '-v' + RULESET) / 'repairs'
    relative = plans / uuid.uuid4().hex
    out = root / relative
    out.mkdir(parents=True, exist_ok=True)
    plan = {'market': 'SZ', 'gaps': GAPS, 'catalog_id': manifest['catalog_id'], 'version': 'sz-tail-1',
            'path': relative.as_posix(), 'dates': {}}
    five_rows = []
    daily_rows = []
    for day, first in GAPS.items():
        stamp = pd.Timestamp(f'{day} {first}')
        bucket = stamp.ceil('5min')
        last = pd.Timestamp(f'{day} 15:00')
        raw_date = day.replace('-', '')
        one_path = next((source / '1min' / day[:4]).glob(raw_date + '*.csv'))
        five_path = next((source / '5min' / day[:4]).glob(raw_date + '*.csv'))
        daily_path = next((daily_root / day[:4]).glob(raw_date + '*.csv'))
        minute = read_quotes(one_path, day)
        five = read_quotes(five_path, day)
        reference, _ = read_daily(daily_path)
        clock = five.datetime.dt.hour * 60 + five.datetime.dt.minute
        five = five.loc[((clock >= 570) & (clock <= 690)) | ((clock > 780) & (clock <= 900))]
        labels = pd.date_range(f'{day} 09:30', f'{day} 11:30', freq='5min').append(
            pd.date_range(f'{day} 13:05', last, freq='5min'))
        minute_labels = pd.date_range(f'{day} 09:30', f'{day} 11:30', freq='min').append(
            pd.date_range(f'{day} 13:01', last, freq='min'))
        minute_groups = {symbol: group.set_index('datetime').sort_index()
                         for symbol, group in minute.groupby('symbol', sort=False)}
        checked = 0
        total_five = 0
        restored_volume = 0.
        for symbol, rows in five.groupby('symbol', sort=False):
            raw = minute_groups.get(symbol)
            if raw is None or not raw.index.equals(minute_labels.astype(raw.index.dtype)) or not raw.loc[stamp:last, 'raw_volume'].eq(0).all():
                continue
            ref = reference.get(symbol[2:])
            rows = rows.set_index('datetime').sort_index()
            if ref is None or ref[4] <= 0 or not rows.index.equals(labels.astype(rows.index.dtype)) or not valid(rows):
                continue
            if not np.allclose(rows.factor, ref[6], rtol=1e-6, atol=1e-8) or not np.allclose(raw.factor, ref[6], rtol=1e-6, atol=1e-8):
                continue
            if not np.isclose(rows.raw_volume.sum(), ref[4]*100, rtol=1e-8, atol=1):
                continue
            if not np.isclose(rows.raw_amount.sum(), ref[5]*10000, rtol=1e-5, atol=10):
                continue
            # Use the native 5-minute session as a whole: vendor 5-minute
            # bars need not allocate trades identically to rounded 1-minute labels.
            deficit = rows.raw_volume.sum() - raw.raw_volume.sum()
            if deficit <= 1 or rows.loc[bucket:last, 'raw_volume'].sum() <= raw.loc[bucket-pd.Timedelta(minutes=4):last, 'raw_volume'].sum():
                continue
            fix = rows[FIELDS].copy()
            fix['instrument'] = symbol
            fix['missing_minutes'] = [max(0., (min(t, last) - max(t-pd.Timedelta(minutes=4), stamp)).total_seconds()/60 + 1) for t in fix.index]

            five_rows.append(fix.reset_index())
            record = dict(zip(FIELDS, [*ref[:4], ref[4]*100, ref[5]*10000, ref[6]]))
            record.update(datetime=pd.Timestamp(day), instrument=symbol, missing_minutes=(last-stamp).total_seconds()/60 + 1)
            daily_rows.append(record)
            restored_volume += deficit
            checked += 1
            total_five += len(fix)
        plan['dates'][day] = {'verified_stock_days': checked, 'replacement_five_minute_bars': total_five,
                             'volume_restored_shares': round(restored_volume),
                             'sources': {key: {'path': str(path), 'size': path.stat().st_size, 'mtime_ns': path.stat().st_mtime_ns}
                                         for key, path in [('1min', one_path), ('5min', five_path), ('day', daily_path)]}}
        print(day, checked, total_five, round(restored_volume), flush=True)
        if not checked:
            raise ValueError(f'No verified replacements for {day}')
    five = pd.concat(five_rows, ignore_index=True)
    day = pd.DataFrame(daily_rows)
    for freq, frame in [('5min', five), ('day', day)]:
        if frame.duplicated(['instrument', 'datetime']).any():
            raise ValueError(f'Duplicate replacement bars: {freq}')
        temp = out / (freq + '.tmp')
        frame.sort_values(['instrument', 'datetime']).to_parquet(temp, index=False)
        temp.replace(out / (freq + '.parquet'))
    write_json(out / 'plan.json', plan)
    write_json(root / plans / 'plan.json', plan)


if __name__ == '__main__':
    main()




