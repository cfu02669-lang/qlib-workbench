"""Immutable public USDT-perpetual snapshots and a Qlib FeatureProvider."""
from pathlib import Path
import datetime as dt
import hashlib
import json
import math
import re

import numpy as np
import pandas as pd
from qlib.config import C
from qlib.data.data import FeatureProvider

from binance_gateway import Client
from storage import atomic_json

ROOT = Path(__file__).resolve().parent
INTERVALS = {'5m': (300000, '5min'), '15m': (900000, '15min'), '1h': (3600000, '60min')}


def normalize(value):
    v = dict(value)
    from binance_strategy import normalize_code
    code_settings = normalize_code(v)
    if code_settings:v.update(short_window=5,long_window=20,direction='both')
    if v.get('market', 'usdm') != 'usdm':
        raise ValueError('此入口为USDT线性永续合约回测')
    env = v.get('environment', 'live')
    if env not in ('live', 'demo'): raise ValueError('行情环境无效')
    symbol = str(v.get('symbol', 'BTCUSDT')).strip().upper()
    if not re.fullmatch(r'[A-Z0-9]{2,25}USDT', symbol): raise ValueError('请输入USDT合约代码，如BTCUSDT')
    interval = v.get('interval', '1h')
    if interval not in INTERVALS: raise ValueError('合约回测支持5分钟、15分钟、1小时')
    step, freq = INTERVALS[interval]
    dates = []
    for key in ('start', 'end'):
        try:
            t = pd.Timestamp(v[key])
            if t.tzinfo is None: t = t.tz_localize('UTC')
            t = t.tz_convert('UTC')
            if pd.isna(t): raise ValueError()
            millis = int(t.timestamp() * 1000)
            if millis % step: raise ValueError()
            dates.append(millis)
        except Exception: raise ValueError('日期须按所选K线周期对齐，页面时间为UTC') from None
    start, end = dates
    if end <= start or end - start > 31 * 86400000: raise ValueError('回测区间须大于0且不超过31天')
    if end + 2 * step > int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000):
        raise ValueError('结束之后需留一根已完成K线，供Qlib确定末端边界')
    out = dict(environment=env, market='usdm', symbol=symbol, interval=interval, freq=freq,
               start=pd.Timestamp(start, unit='ms').isoformat(), end=pd.Timestamp(end, unit='ms').isoformat(),
               start_ms=start, end_ms=end, step_ms=step)
    ranges = {'cash': (10000., 10., 1e9), 'leverage': (2., 1., 20.), 'margin_fraction': (.2, .001, .9),
              'fee_rate': (.0005, 0., .01), 'slippage_bps': (2., 0., 100.),
              'maintenance_rate': (.005, .0001, .2), 'liquidation_fee': (.005, 0., .05)}
    for key, (default, lo, hi) in ranges.items():
        try: x = float(v.get(key, default))
        except Exception: raise ValueError(key + '参数无效') from None
        if isinstance(v.get(key), bool) or not math.isfinite(x) or not lo <= x <= hi: raise ValueError(key + '超出范围')
        out[key] = x
    for key, default in [('short_window', 5), ('long_window', 20)]:
        try: x = float(v.get(key, default))
        except Exception: raise ValueError('均线窗口须为整数') from None
        if isinstance(v.get(key), bool) or not math.isfinite(x) or x != int(x) or not 1 <= x <= 300: raise ValueError('均线窗口须为1至300的整数')
        out[key] = int(x)
    if out['short_window'] >= out['long_window']: raise ValueError('短线窗口必须小于长线窗口')
    if code_settings:
        out.update(code_settings)
        out['long_window'] = out['history_bars']-1
    if out['maintenance_rate'] + out['fee_rate'] >= 1 / out['leverage']:
        raise ValueError('所设维持保证金率过高，开仓后可能立即触发强平')
    out['direction'] = v.get('direction', 'both')
    if out['direction'] not in ('both', 'long'): raise ValueError('方向选择无效')
    ident=v.get('snapshot_id')
    if ident:
        if not isinstance(ident,str) or not ident.isalnum():raise ValueError('无效行情快照ID')
        path=ROOT/'data/binance_snapshots'/ident
        try:source=json.loads((path/'source.json').read_text(encoding='utf-8'))
        except Exception:raise ValueError('本地行情快照不存在或尚未完成') from None
        if source.get('symbol')!=symbol or source.get('environment')!=env or source.get('freq')!=freq:
            raise ValueError('交易对、环境或周期与本地快照不匹配')
        out['snapshot_id']=ident
    return out


def snapshots():
    out=[]
    for path in sorted((ROOT/'data/binance_snapshots').glob('*/source.json'),key=lambda p:p.stat().st_mtime,reverse=True):
        try:
            s=json.loads(path.read_text(encoding='utf-8'))
            if s.get('status')!='ready' or s.get('freq') not in ('5min','15min','60min'):continue
            lines=(path.parent/'calendars'/(s['freq']+'.txt')).read_text().splitlines()
            out.append({'id':path.parent.name,'symbol':s['symbol'],'environment':s['environment'],'freq':s['freq'],
                        'first_ms':int(pd.Timestamp(lines[0]).timestamp()*1000),
                        'last_ms':int(pd.Timestamp(lines[-1]).timestamp()*1000),'bars':len(lines)})
        except Exception:continue
    return {'snapshots':out}


def paged(client, path, params, start, end, field, advance, progress):
    rows, cursor = [], start
    for _ in range(100):
        part = client.get(path, {**params, 'startTime': cursor, 'endTime': end, 'limit': 1000})
        if not isinstance(part, list): raise ValueError('历史接口未返回列表')
        if not part: break
        times = [int(r[field]) for r in part]
        if times != sorted(set(times)) or times[0] < cursor or times[-1] > end:
            raise ValueError('历史接口时间顺序或范围异常')
        rows.extend(part)
        cursor = times[-1] + advance
        progress('download', '下载公开合约历史数据', f'{path.rsplit("/",1)[-1]}：已读取{len(rows)}条')
        if cursor > end: break
    else: raise ValueError('历史接口分页过多，请缩短区间')
    return rows


def candles(rows, step, mark=False):
    result = []
    for r in rows:
        numbers = list(map(float, r[1:6]))
        if not all(math.isfinite(x) for x in numbers) or min(numbers[:4]) <= 0 or numbers[4] < 0:
            raise ValueError('历史K线含非有限或非法价格/成交量')
        o,h,l,c,vol = numbers
        if not l <= min(o,c) <= max(o,c) <= h or int(r[6]) != int(r[0]) + step - 1:
            raise ValueError('历史K线价格关系或结束时间无效')
        result.append({'time':int(r[0]), 'open':o, 'high':h, 'low':l, 'close':c,
                       'volume':vol, 'amount':0. if mark else float(r[7])})
    if not result: raise ValueError('历史行情为空，请核对品种和环境')
    data = pd.DataFrame(result).set_index('time').sort_index()
    if not data.index.is_unique: raise ValueError('历史K线重复')
    return data


def funding_events(events, step):
    funding, seen = [], set()
    for r in events:
        t, rate, price = int(r['fundingTime']), float(r['fundingRate']), float(r.get('markPrice') or 'nan')
        if not math.isfinite(rate) or not math.isfinite(price) or price <= 0: raise ValueError('资金费缺少有效结算标记价')
        offset = t % step
        if offset > 1000: raise ValueError('资金费事件在K线中途；当前版本拒绝假设其与盘中强平的先后顺序')
        aligned = t-offset
        if aligned in seen: raise ValueError('同一K线边界有重复资金费事件')
        seen.add(aligned)
        funding.append({'time':aligned, 'source_time':t, 'offset_ms':offset, 'rate':rate, 'mark_price':price})
    return funding


def contract_rules(item):
    if not item or item.get('contractType') != 'PERPETUAL' or item.get('marginAsset') != 'USDT':
        raise ValueError('当前仅支持USDT保证金线性永续合约')
    filters = {x['filterType']:x for x in item['filters']}
    lot = filters.get('MARKET_LOT_SIZE', filters.get('LOT_SIZE', {}))
    rules = {'step_size':float(lot['stepSize']), 'min_qty':float(lot['minQty']),
             'max_qty':float(lot['maxQty']),
             'min_notional':float(filters.get('MIN_NOTIONAL', {}).get('notional', 0))}
    if rules['step_size'] <= 0: raise ValueError('交易数量步长无效')
    if not all(math.isfinite(x) and x >= 0 for x in rules.values()) or rules['max_qty'] < rules['min_qty']:
        raise ValueError('交易规则无效')
    return rules


def verified_snapshot(folder, expected):
    from io import BytesIO
    root = Path(folder).resolve()
    def read(name):
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            raise ValueError('快照文件越界')
        return path.read_bytes()

    meta = json.loads(read('source.json'))
    freq = meta.get('freq')
    if (meta.get('status') != 'ready' or meta.get('market') != 'usdm'
            or meta.get('environment') not in ('demo', 'live')
            or freq not in {f for _, f in INTERVALS.values()}
            or any(meta.get(k) != expected[k] for k in ('symbol','environment','freq') if k in expected)):
        raise ValueError('快照状态、合约、环境或频率不匹配')
    calendar = f'calendars/{freq}.txt'
    names = {'quotes.parquet','funding.json','exchange_rules.json',calendar,'instruments/all.txt'}
    hashes = meta.get('sha256')
    if not isinstance(hashes, dict) or set(hashes) != names:
        raise ValueError('快照清单不完整或包含未知路径')
    blobs = {}
    for name in names:
        blobs[name] = read(name)
        if hashlib.sha256(blobs[name]).hexdigest() != hashes[name]:
            raise ValueError('币安行情快照已变化，拒绝复用：' + name)
    item = json.loads(blobs['exchange_rules.json'])
    if item['symbol'] != meta['symbol'] or contract_rules(item) != meta['rules']:
        raise ValueError('快照合约规则不一致')
    frame = pd.read_parquet(BytesIO(blobs['quotes.parquet']))
    index = frame.index
    if (frame.empty or not isinstance(index, pd.DatetimeIndex)
            or not index.equals(pd.date_range(index[0], periods=len(index), freq=freq))
            or blobs[calendar].decode().splitlines() != list(index.strftime('%Y-%m-%d %H:%M:%S'))
            or blobs['instruments/all.txt'].decode().split() !=
               [meta['symbol'], *str(index[0]).split(), *str(index[-1]).split()]):
        raise ValueError('快照行情、日历或合约范围不一致')
    fields = ['open','high','low','close','mark_open','mark_high','mark_low','mark_close','volume','amount']
    if (not set(fields).issubset(frame.columns) or not np.isfinite(frame[fields].to_numpy()).all()
            or (frame[fields[:8]] <= 0).any().any() or (frame[fields[8:]] < 0).any().any()):
        raise ValueError('快照价格或成交量无效')
    funding = json.loads(blobs['funding.json'])
    step = int(pd.Timedelta(freq).total_seconds()*1000)
    if (not isinstance(funding, list) or len(funding) != meta['funding_events']
            or funding != funding_events([dict(fundingTime=e['source_time'], fundingRate=e['rate'],
                                               markPrice=e['mark_price']) for e in funding], step)):
        raise ValueError('资金费记录不一致')
    return frame, funding, meta


def download(v, folder, progress):
    folder = Path(folder); folder.mkdir(parents=True, exist_ok=False)
    # Public routes only. Never decrypt, reuse, or transmit account credentials.
    client = Client({'environment':v['environment'], 'market':'usdm'})
    step = v['step_ms']; first = v['start_ms'] - (v['long_window'] + 2) * step
    last = v['end_ms'] + step
    params = {'symbol':v['symbol'], 'interval':v['interval']}
    raw = paged(client, '/fapi/v1/klines', params, first, last, 0, step, progress)
    mark = paged(client, '/fapi/v1/markPriceKlines', params, first, last, 0, step, progress)
    data, prices = candles(raw, step), candles(mark, step, mark=True)
    expected = pd.Index(range(first, last + 1, step))
    if not data.index.equals(expected) or not prices.index.equals(expected):
        raise ValueError('成交或标记价格K线不连续，或预热/末端行情不足；不以补零代替')
    data = data.join(prices[['open','high','low','close']].add_prefix('mark_'))
    events = paged(client, '/fapi/v1/fundingRate', {'symbol':v['symbol']},
                   v['start_ms'], v['end_ms'] + step - 1, 'fundingTime', 1, progress)
    funding = funding_events(events, step)
    if v['end_ms'] - v['start_ms'] >= 86400000 and not funding:
        raise ValueError('超过一天区间未取得资金费记录，不能按零资金费发布结果')
    info = client.get('/fapi/v1/exchangeInfo')
    item = next((x for x in info.get('symbols', []) if x['symbol'] == v['symbol']), None)
    rules = contract_rules(item)
    data.index = pd.to_datetime(data.index, unit='ms'); data.index.name = 'datetime'
    data.to_parquet(folder/'quotes.parquet')
    atomic_json(folder/'funding.json', funding)
    atomic_json(folder/'exchange_rules.json', item)
    cal = folder/'calendars'; cal.mkdir()
    (cal/(v['freq']+'.txt')).write_text('\n'.join(data.index.strftime('%Y-%m-%d %H:%M:%S'))+'\n',encoding='utf-8')
    (folder/'instruments').mkdir()
    (folder/'instruments/all.txt').write_text(f"{v['symbol']}\t{data.index[0]}\t{data.index[-1]}\n",encoding='utf-8')
    files = ['quotes.parquet','funding.json','exchange_rules.json','calendars/'+v['freq']+'.txt','instruments/all.txt']
    manifest = {'symbol':v['symbol'], 'environment':v['environment'], 'market':'usdm', 'freq':v['freq'],
                'downloaded_at':dt.datetime.now(dt.timezone.utc).isoformat(), 'public_host':client.base,
                'rules':rules, 'funding_events':len(funding), 'sha256':{n:hashlib.sha256((folder/n).read_bytes()).hexdigest() for n in files},
                'rules_vintage':'download_time_snapshot_not_historical',
                'funding_clock_policy':'preserve_source_time; offsets_0_to_1000ms_anchored_to_bar_open_before_new_orders',
                'status':'ready'}
    atomic_json(folder/'source.json',manifest)
    return data, funding, manifest


class BinanceFeatureProvider(FeatureProvider):
    def __init__(self): self.cache = {}

    def feature(self, instrument, field, start_index, end_index, freq):
        root = Path(C.dpm.get_data_uri(freq)).resolve()
        key = (root,str(freq))
        if key not in self.cache:
            data, _, manifest = verified_snapshot(root, {'freq':str(freq)})
            data = data.reset_index(drop=True)
            data['factor'] = 1.; data['vwap'] = data.amount / data.volume.replace(0,np.nan)
            self.cache[key] = (data,manifest)
        data, manifest = self.cache[key]
        name = str(field).lstrip('$')
        if str(instrument).upper() != manifest['symbol'] or name not in data:
            return pd.Series(dtype=np.float32)
        return data[name].loc[max(0,int(start_index)):int(end_index)].astype(np.float32)
