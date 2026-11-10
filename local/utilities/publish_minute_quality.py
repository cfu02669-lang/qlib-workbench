"""Verify and publish the cleaned view on the current indexed Qlib source."""
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
import json

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from audit_minute_quality import ROOT, RULESET, write_json
from minute_source import (
    CONFIRMED_GAP, REFERENCE_REPAIR, REFERENCE_FACTOR_CONFLICT,
    QUALITY_VERSION, IndexedMinuteFeatureProvider,
)


def main():
    root = ROOT / 'data/cn_1min_history'
    marker = root / 'source.json'
    manifest = json.loads(marker.read_text(encoding='utf-8'))
    catalog = manifest['catalog_id']
    audit_dir = root / 'audit' / (catalog + '-v' + RULESET)
    summary_path = audit_dir / 'summary.json'
    summary = json.loads(summary_path.read_text(encoding='utf-8'))
    counts = summary['counts']
    if (summary['files'], counts['rows'], summary['catalog_id']) != (manifest['source_files'], manifest['source_rows'], catalog):
        raise ValueError('全库扫描报告不对应当前目录索引')
    if counts['daily_reference_files'] != summary['files']:
        raise ValueError('分钟源和本地日线参考的日期未对齐')
    plan_path = audit_dir / 'repairs/plan.json'
    plan = json.loads(plan_path.read_text(encoding='utf-8'))
    if plan['catalog_id'] != catalog:
        raise ValueError('修复计划不对应当前索引')
    for entry in plan['dates'].values():
        for item in entry['sources'].values():
            stat = Path(item['path']).stat()
            if (stat.st_size, stat.st_mtime_ns) != (item['size'], item['mtime_ns']):
                raise ValueError(f"参考源已变化，请重新生成修复记录：{item['path']}")
    factor_conflicts = defaultdict(list)
    for file in sorted((audit_dir / 'days').glob('*.json')):
        if not json.loads(file.read_text(encoding='utf-8'))['counts']['daily_factor_diff_stock_days']:
            continue
        frame = pq.read_table(audit_dir / 'exceptions' / (file.stem + '.parquet')).to_pandas()
        for value in frame.loc[(frame['flags'] & 16384) != 0, 'symbol']:
            number, market = value.split('.')
            factor_conflicts[market + number].append(file.stem)
    if sum(map(len, factor_conflicts.values())) != counts['daily_factor_diff_stock_days']:
        raise ValueError('复权因子冲突明细与汇总不符')
    plan['factor_conflicts'] = dict(factor_conflicts)
    folder = root / plan['path']
    digest = sha256(json.dumps(plan, sort_keys=True).encode())
    for freq in ('5min', 'day'):
        digest.update((folder / (freq + '.parquet')).read_bytes())
    plan['version'] += '-' + digest.hexdigest()[:12]
    candidate = {**manifest, 'quality_repairs': plan, 'quality_version': QUALITY_VERSION + '+' + plan['version']}
    candidate['quality_audit'] = {
        'status': 'complete', 'files': summary['files'], 'rows': counts['rows'],
        'summary': summary_path.relative_to(root).as_posix(),
        'repairs': (folder / 'plan.json').relative_to(root).as_posix(),
        'repaired_stock_days': sum(x['verified_stock_days'] for x in plan['dates'].values()),
        'repaired_five_minute_bars': sum(x['replacement_five_minute_bars'] for x in plan['dates'].values()),
        'factor_conflict_stock_days': counts['daily_factor_diff_stock_days'],
    }
    candidate['price_policy'] = '价格乘当日复权因子，成交量除因子。日线含有效开盘记录、排除盘后，OHLC取实际有成交的分钟；四个已核实的深市缺口日使用本地同频率参考行情修复受影响股票的日线和5分钟线。'
    candidate['quality_policy'] = '全量核验并记录异常，原始CSV留档；查询时按股票和时间去重、排序，隔离坏价、冲突因子及异常量额。缺失分钟不插值。完整扫描、修复计划和验收结果按索引版本归档。'
    checks = verify(root, candidate, folder)
    validation_path = audit_dir / 'repair_verification.json'
    write_json(validation_path, {'catalog_id': catalog, 'quality_version': candidate['quality_version'], **checks})
    candidate['quality_audit']['repair_verification'] = validation_path.relative_to(root).as_posix()
    if json.loads(marker.read_text(encoding='utf-8')) != manifest:
        raise ValueError('数据入口在验收期间发生变动，请重新验收')
    write_json(marker, candidate)
    print(json.dumps(candidate['quality_audit'], ensure_ascii=False, indent=2), flush=True)


def verify(root, candidate, folder):
    plan = candidate['quality_repairs']
    provider = IndexedMinuteFeatureProvider()
    reference_days = pd.read_parquet(folder / 'day.parquet')
    five_all = pd.read_parquet(folder / '5min.parquet')
    assert len(reference_days) == candidate['quality_audit']['repaired_stock_days']
    assert len(five_all) == candidate['quality_audit']['repaired_five_minute_bars']
    records = []
    for day, first in plan['gaps'].items():
        samples = reference_days.loc[reference_days.datetime.eq(pd.Timestamp(day))]
        row = samples.loc[samples.instrument.eq('SZ000001')].iloc[0] if 'SZ000001' in set(samples.instrument) else samples.iloc[0]
        code, year = row.instrument, int(day[:4])
        minute = provider._year(root, candidate, code, year, '1min')
        window = minute.loc[f'{day} {first}':f'{day} 15:00']
        assert len(window) == row.missing_minutes and window.close.isna().all() and window.tradable.eq(0).all()
        assert ((window.quality.astype(int) & CONFIRMED_GAP) != 0).all()
        assert minute.loc[f'{day} 10:00', 'close'] > 0
        five = provider._year(root, candidate, code, year, '5min').loc[day:day]
        daily = provider._year(root, candidate, code, year, 'day').loc[pd.Timestamp(day)]
        assert len(five) == 49 and ((five.quality.astype(int) & REFERENCE_REPAIR) != 0).all()
        assert int(daily.quality) & REFERENCE_REPAIR
        np.testing.assert_allclose([daily.raw_close, daily.factor, daily.raw_volume],
                                   [row.raw_close, row.factor, row.raw_volume], rtol=1e-9)
        np.testing.assert_allclose(five.raw_volume.sum(), daily.raw_volume, rtol=1e-8, atol=1)
        records.append({'day': day, 'sample': code, 'masked_1min_bars': len(window),
                        'verified_5min_bars': len(five), 'daily_volume_matches': True})
        print('repair verified', day, code, flush=True)
    for code, days in plan['factor_conflicts'].items():
        by_year = defaultdict(list)
        for day in days:
            by_year[int(day[:4])].append(day)
        for year, dates in by_year.items():
            daily = provider._year(root, candidate, code, year, 'day').loc[pd.to_datetime(dates)]
            assert daily.close.isna().all() and daily.tradable.eq(0).all()
            assert ((daily.quality.astype(int) & REFERENCE_FACTOR_CONFLICT) != 0).all()
    return {'source_repair_samples': records, 'factor_conflict_stock_days_quarantined': sum(map(len, plan['factor_conflicts'].values()))}


if __name__ == '__main__':
    main()

