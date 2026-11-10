"""Reconcile the dates with market-wide volume discrepancies."""
from collections import Counter
from pathlib import Path
import json
import sys

import numpy as np
import pyarrow.csv as csv
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'utilities'))
import audit_minute_quality as q


def main():
    base = ROOT.parents[1] / '历史数据'
    daily = base / '每日日线' / '按交易日'
    minute = base / 'A股分钟行情'
    data = ROOT / 'data/cn_1min_history'
    catalog = json.loads((data / 'source.json').read_text(encoding='utf-8'))['catalog_id']
    out = data / 'audit' / (catalog + '-v' + q.RULESET)
    report = {}
    for d in ['20150305', '20150428', '20150701', '20160122']:
        day = f'{d[:4]}-{d[4:6]}-{d[6:]}'
        details = pq.read_table(out / 'exceptions' / f'{day}.parquet').to_pandas()
        affected = details.loc[(details['flags'] & 32768) != 0, 'symbol']
        refs, _ = q.read_daily(next((daily / d[:4]).glob(d + '*.csv')))
        row = {'volume_diff_stocks': len(affected), 'by_market': dict(Counter(affected.str[-2:]))}
        for freq in ('1min', '5min'):
            file = next((minute / freq / d[:4]).glob(d + '*.csv'))
            table = csv.read_csv(file, convert_options=q.MINUTE_CONVERT).to_pandas()
            table.columns = ['symbol', 'time', 'open', 'high', 'low', 'close', 'volume', 'amount', 'factor']
            selected = table[table.symbol.isin(affected)]
            time = selected.groupby('time', observed=True).volume.agg(total='sum', zero_share=lambda s: s.eq(0).mean())
            totals = selected.groupby('symbol', observed=True).volume.sum()
            expected = np.array([refs[code[:6]][4] * 100 for code in totals.index])
            delta = totals.to_numpy() / expected - 1
            row[freq] = {'delta_quantiles': np.quantile(delta, [0, .1, .5, .9, 1]).tolist(),
                         'lowest_volume_bars': [[str(t)[11:16], r.total, r.zero_share] for t, r in time.nsmallest(12, 'total').iterrows()]}
        report[day] = row
        print(day, row, flush=True)
    q.write_json(out / 'market_volume_investigation.json', report)


if __name__ == '__main__':
    main()

