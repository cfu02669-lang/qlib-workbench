"""Qlib FeatureProvider backed by indexed, immutable historical minute CSVs."""
from pathlib import Path
from collections import OrderedDict
import sqlite3,json,io,hashlib,os,uuid
import numpy as np
import pandas as pd
from qlib.data.data import FeatureProvider
from qlib.config import C
from filelock import FileLock

COLUMNS={'证券代码':'symbol','分钟时间':'datetime','开盘价（元）':'raw_open','最高价（元）':'raw_high','最低价（元）':'raw_low','收盘价（元）':'raw_close','成交量':'raw_volume','成交额':'raw_amount','复权因子':'factor'}
NUMERIC=['raw_open','raw_high','raw_low','raw_close','raw_volume','raw_amount','factor']


QUALITY_VERSION = '2'
PRICE_FIELDS = ['raw_open', 'raw_high', 'raw_low', 'raw_close']
BAD_PRICE, BAD_FACTOR, BAD_TURNOVER, CONFLICT, BAD_OHLC, VWAP_WARNING = (1, 2, 4, 8, 16, 32)
OUTSIDE_CONTINUOUS, FACTOR_CONFLICT, INCOMPLETE, NO_TRADES, TURNOVER_CONFLICT = (64, 128, 256, 512, 1024)
CONFIRMED_GAP, REFERENCE_REPAIR, REFERENCE_FACTOR_CONFLICT = (2048, 4096, 8192)


def session_masks(index):
    clock = index.hour * 60 + index.minute
    regular = ((clock > 570) & (clock <= 690)) | ((clock > 780) & (clock <= 900))
    return regular | (clock == 570) | (clock == 780), regular


def clean_quotes(data, *, minute=False):
    data = data.copy()
    for name in NUMERIC:
        data[name] = pd.to_numeric(data[name], errors='coerce')
    prices = data[PRICE_FIELDS]
    bad_price = ~np.isfinite(prices).all(axis=1) | (prices <= 0).any(axis=1)
    bad_ohlc = ~bad_price & (
        (data.raw_open < data.raw_low) | (data.raw_open > data.raw_high)
        | (data.raw_close < data.raw_low) | (data.raw_close > data.raw_high)
    )
    bad_factor = ~np.isfinite(data.factor) | (data.factor <= 0)
    bad_volume = ~np.isfinite(data.raw_volume) | (data.raw_volume < 0)
    bad_amount = ~np.isfinite(data.raw_amount) | (data.raw_amount < 0)
    turnover_conflict = (data.raw_volume == 0) & (data.raw_amount > 0)
    conflict = data.get('_conflict', pd.Series(False, index=data.index)).astype(bool)
    core = bad_price | bad_ohlc | bad_factor | bad_volume | conflict | turnover_conflict
    data['_bad_traded'] = (core & (data.raw_volume > 0)) | bad_volume | conflict | turnover_conflict
    data['_bad_amount'] = bad_amount & (data.raw_volume > 0)
    data['_factor_observed'] = data.factor.where(~bad_factor & ~conflict)
    data['factor'] = data['_factor_observed']
    data[PRICE_FIELDS] = prices.where(~core, axis=0)
    data['raw_volume'] = data.raw_volume.where(~(bad_volume | conflict | turnover_conflict))
    data['raw_amount'] = data.raw_amount.where(~(bad_amount | conflict | turnover_conflict))
    for name in ['open', 'high', 'low', 'close']:
        data[name] = data['raw_' + name] * data.factor
    data['volume'] = (data.raw_volume / data.factor).where(~core | data.raw_volume.eq(0))
    data['amount'] = data.raw_amount.where(~core | data.raw_volume.eq(0))
    vwap = data.raw_amount / data.raw_volume.where(data.raw_volume > 0)
    mismatch = (vwap < data.raw_low * .98) | (vwap > data.raw_high * 1.02)
    data['vwap'] = (vwap * data.factor).where(~mismatch & ~core)
    tradable = ~core & (data.raw_volume > 0)
    outside = ~session_masks(data.index)[1] if minute else np.zeros(len(data), dtype=bool)
    data['tradable'] = (tradable & ~outside).astype(float)
    flags = np.zeros(len(data), dtype=np.int32)
    for bit, mask in [(BAD_PRICE, bad_price), (BAD_FACTOR, bad_factor),
                      (BAD_TURNOVER, bad_volume | bad_amount), (CONFLICT, conflict),
                      (BAD_OHLC, bad_ohlc), (VWAP_WARNING, mismatch),
                      (OUTSIDE_CONTINUOUS, outside), (TURNOVER_CONFLICT, turnover_conflict)]:
        flags[np.asarray(mask)] |= bit
    data['quality'] = flags.astype(float)
    return data


def clean_minute_rows(frame):
    """Resolve identical keys, isolate ambiguous keys and normalize row order."""
    for name in NUMERIC:
        frame[name] = pd.to_numeric(frame[name], errors='coerce')
    original = len(frame)
    frame = frame.drop_duplicates(subset=['datetime'] + NUMERIC)
    exact = original - len(frame)
    frame = frame.set_index('datetime').sort_index(kind='stable')
    conflicts = frame.index.duplicated(keep=False)
    frame['_conflict'] = conflicts
    frame = frame.loc[~frame.index.duplicated(keep='first')].copy()
    frame.loc[frame['_conflict'], NUMERIC] = np.nan
    clean = clean_quotes(frame, minute=True)
    # Conflicting observations have no reliable adjustment basis for that day.
    session, regular = session_masks(clean.index)
    factors = clean['_factor_observed'].where(session)
    mixed = factors.groupby(clean.index.normalize()).transform('nunique').gt(1)
    if mixed.any():
        clean.loc[mixed, NUMERIC + ['open', 'high', 'low', 'close', 'volume', 'amount', 'vwap']] = np.nan
        clean.loc[mixed, 'tradable'] = 0
        clean.loc[mixed, '_bad_traded'] = True
        clean.loc[mixed, 'quality'] = clean.loc[mixed, 'quality'].astype(int) | FACTOR_CONFLICT
    stats = {
        'source_rows': original,
        'identical_duplicate_rows_removed': exact,
        'conflicting_timestamps_isolated': int(frame['_conflict'].sum()),
        'regular_minutes_present': int(regular.sum()),
        'flagged_rows': {
            str(bit): int(((clean.quality.astype(int) & bit) != 0).sum())
            for bit in (BAD_PRICE, BAD_FACTOR, BAD_TURNOVER, CONFLICT, BAD_OHLC, VWAP_WARNING,
                        OUTSIDE_CONTINUOUS, FACTOR_CONFLICT, TURNOVER_CONFLICT)
        },
    }
    return clean, stats


def aggregate_quotes(data, freq):
    session, regular = session_masks(data.index)
    if freq == 'day':
        data = data.loc[session].copy()
        regular = regular[session]
        keys = data.index.normalize()
        expected = 240
    elif freq == '5min':
        data = data.copy()
        keys = data.index.ceil('5min')
        expected = np.where(session_masks(keys)[1], 5, 0)
    else:
        raise ValueError('Unsupported aggregation')
    if data.empty:
        return pd.DataFrame()
    data['_regular_minute'] = regular & ((data.quality.astype(int) & CONFIRMED_GAP) == 0)
    grouped = data.groupby(keys, sort=True)
    starts = np.r_[0, np.flatnonzero(np.asarray(keys[1:] != keys[:-1])) + 1]
    prices = grouped[PRICE_FIELDS].agg({'raw_open': 'first', 'raw_high': 'max', 'raw_low': 'min', 'raw_close': 'last'})
    traded = data.loc[data.raw_volume.gt(0) & data.raw_close.notna(), PRICE_FIELDS]
    traded_keys = keys[data.raw_volume.gt(0) & data.raw_close.notna()]
    traded_prices = traded.groupby(traded_keys, sort=True).agg({
        'raw_open': 'first', 'raw_high': 'max', 'raw_low': 'min', 'raw_close': 'last',
    })
    # Zero-volume placeholders can be displayed, but cannot set traded OHLC.
    out = prices.assign(factor=grouped.factor.first())
    out.loc[traded_prices.index, PRICE_FIELDS] = traded_prices

    out[['raw_volume', 'raw_amount']] = grouped[['raw_volume', 'raw_amount']].sum(min_count=1)
    out.loc[grouped['_bad_amount'].any(), 'raw_amount'] = np.nan
    missing = np.maximum(0, (expected if freq == 'day' else expected[starts]) - grouped['_regular_minute'].sum())
    no_trades = out.raw_volume.eq(0)
    factor_conflict = grouped['_factor_observed'].nunique().gt(1)
    corrupt = grouped['_bad_traded'].any() | factor_conflict
    incomplete = missing.gt(0)
    unusable = corrupt | incomplete
    out.loc[unusable, NUMERIC] = np.nan
    if freq == 'day':
        # Remove vendor placeholder prices from signals on complete zero-volume days.
        out.loc[no_trades, PRICE_FIELDS] = np.nan
    result = clean_quotes(out)
    inherited = np.bitwise_or.reduceat(data.quality.to_numpy(dtype=np.int32), starts)
    if freq == 'day':
        inherited &= ~OUTSIDE_CONTINUOUS
    result_flags = result.quality.astype(int) | inherited
    result_flags.loc[factor_conflict] |= FACTOR_CONFLICT
    result_flags.loc[incomplete] |= INCOMPLETE
    result_flags.loc[no_trades & ~unusable] |= NO_TRADES
    result['quality'] = result_flags.astype(float)
    result['bar_count'] = grouped.size().astype(float)
    result['missing_minutes'] = missing.astype(float)
    if freq == '5min':
        result.loc[~session_masks(result.index)[1], 'tradable'] = 0.
    return result


class IndexedMinuteFeatureProvider(FeatureProvider):
    def __init__(self):
        self._roots={};self._frames=OrderedDict()

    def _root(self,freq):
        root=Path(C.dpm.get_data_uri(freq)).resolve()
        if root not in self._roots:
            manifest=json.loads((root/'source.json').read_text(encoding='utf-8'))
            if manifest.get('status')!='ready':raise ValueError('分钟源索引尚未完成')
            from data_access import validate_catalog
            validate_catalog(root,manifest)
            calendars={f:pd.DatetimeIndex(pd.to_datetime((root/'calendars'/(f+'.txt')).read_text().splitlines())) for f in manifest['frequencies']}
            self._roots[root]=(manifest,calendars)
        return root,*self._roots[root]

    def _raw_year(self,root,manifest,code,year):
        con=sqlite3.connect(f'file:{(root/"catalog.sqlite").as_posix()}?mode=ro',uri=True)
        try:
            blocks=con.execute('SELECT s.path,s.size,s.mtime_ns,s.header,b.offset,b.length FROM blocks b JOIN sources s ON s.id=b.source_id WHERE b.symbol=? AND s.day>=? AND s.day<=? ORDER BY s.day,b.offset',(code,f'{year}-01-01',f'{year}-12-31')).fetchall()
        finally:con.close()
        if not blocks:return pd.DataFrame(),{'source_rows':0}
        source=Path(manifest['source_root']);pieces=[];last_path=None;stream=None
        try:
            for relative,size,mtime,header,offset,length in blocks:
                if relative!=last_path:
                    if stream:stream.close()
                    path=(source/relative).resolve()
                    if not path.is_relative_to(source.resolve()):raise ValueError('Source path escaped dataset')
                    stat=path.stat()
                    if stat.st_size!=size or stat.st_mtime_ns!=mtime:raise ValueError('原始CSV已变动，请先重建索引：'+relative)
                    stream=path.open('rb');last_path=relative
                stream.seek(offset);piece=stream.read(length)
                if len(piece)!=length:raise ValueError('读取源数据块长度不符')
                pieces.append(piece.rstrip(b'\r\n'))
        finally:
            if stream:stream.close()
        payload=blocks[0][3].encode('utf-8')+b'\n'+b'\n'.join(pieces)+b'\n'
        frame=pd.read_csv(io.BytesIO(payload),usecols=list(COLUMNS),dtype={'证券代码':str},low_memory=False).rename(columns=COLUMNS)
        expected=code[2:]+'.'+code[:2]
        if not frame.symbol.eq(expected).all():raise ValueError('索引股票代码与数据块不一致')
        frame['datetime']=pd.to_datetime(frame.datetime,format='%Y-%m-%d %H:%M:%S',errors='raise')
        return clean_minute_rows(frame)

    def _flag_confirmed_gaps(self, raw, gaps):
        for day, first in gaps.items():
            first_time = pd.Timestamp(f'{day} {first}')
            end_time = pd.Timestamp(f'{day} 15:00')
            traded = raw.loc[day:day, 'raw_volume'].gt(0).any()
            if not traded:
                continue
            gap = (raw.index >= first_time) & (raw.index <= end_time) & raw.raw_volume.eq(0)
            raw.loc[gap, NUMERIC + ['open', 'high', 'low', 'close', 'volume', 'amount', 'vwap']] = np.nan
            raw.loc[gap, 'tradable'] = 0
            raw.loc[gap, '_bad_traded'] = True
            raw.loc[gap, 'quality'] = raw.loc[gap, 'quality'].astype(int) | CONFIRMED_GAP

    def _flag_factor_disagreement(self, raw, days):
        conflict = raw.index.normalize().isin(pd.to_datetime(days))
        raw.loc[conflict, ['factor', 'open', 'high', 'low', 'close', 'volume', 'amount', 'vwap']] = np.nan
        raw.loc[conflict, 'tradable'] = 0
        raw.loc[conflict, '_bad_traded'] = True
        raw.loc[conflict, 'quality'] = raw.loc[conflict, 'quality'].astype(int) | REFERENCE_FACTOR_CONFLICT


    def _apply_repairs(self, frame, directory, code, year, freq):
        if frame.empty:
            return frame
        patch = pd.read_parquet(directory / (freq + '.parquet'), filters=[('instrument', '=', code)])
        patch = patch.loc[patch.datetime.dt.year.eq(year)].set_index('datetime')
        if patch.empty:
            return frame
        if not patch.index.is_unique or not patch.index.isin(frame.index).all():
            raise ValueError('修复行情与分钟索引的日期不一致')
        repaired = clean_quotes(patch)
        repaired['quality'] = repaired.quality.astype(int) | REFERENCE_REPAIR
        fields = NUMERIC + ['open', 'high', 'low', 'close', 'volume', 'amount', 'vwap',
                            'tradable', 'quality', 'missing_minutes']
        frame.loc[repaired.index, fields] = repaired[fields]
        return frame


    def _year(self,root,manifest,code,year,freq):
        repair = manifest.get('quality_repairs', {})
        gaps = {day: first for day, first in repair.get('gaps', {}).items() if day[:4] == str(year)}
        if code[:2] != repair.get('market'):
            gaps = {}
        if gaps:
            directory = (root / repair['path']).resolve()
            if repair['catalog_id'] != manifest['catalog_id'] or not directory.is_relative_to(root.resolve()):
                raise ValueError('修复行情与当前索引版本不匹配')
        conflicts = [day for day in repair.get('factor_conflicts', {}).get(code, []) if day[:4] == str(year)]
        cache_key = manifest['catalog_id'] + '-quality-' + QUALITY_VERSION
        if gaps or conflicts:
            cache_key += '-repair-' + repair['version']
        cache = root / 'cache' / cache_key / 'day'
        cache.mkdir(parents=True, exist_ok=True)

        path=cache/f'{code}_{year}.parquet'
        if freq=='day' and path.exists():return pd.read_parquet(path)
        with FileLock(str(path)+'.lock',timeout=180):
            if freq=='day' and path.exists():return pd.read_parquet(path)
            raw,stats=self._raw_year(root,manifest,code,year)
            if raw.empty:return pd.DataFrame()
            quality=root/'quality'/cache_key;quality.mkdir(parents=True,exist_ok=True)
            report=quality/f'{code}_{year}.json';temp=report.with_name(report.name+'.'+uuid.uuid4().hex+'.tmp');temp.write_text(json.dumps(stats,ensure_ascii=False,indent=2),encoding='utf-8');temp.replace(report)
            if gaps:
                self._flag_confirmed_gaps(raw, gaps)
            if conflicts:
                self._flag_factor_disagreement(raw, conflicts)
            daily=aggregate_quotes(raw,'day')
            if gaps:
                daily=self._apply_repairs(daily, directory, code, year, 'day')
            # Persist only small derived daily bars. Minute values remain in the original CSVs.
            if not daily.empty:
                temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp');daily.to_parquet(temporary,engine='pyarrow');temporary.replace(path)
            if freq=='day':return daily
            if freq=='5min':
                five=aggregate_quotes(raw,'5min')
                return self._apply_repairs(five, directory, code, year, '5min') if gaps else five
            return raw

    def _auxiliary(self,root,manifest,code,freq):
        if freq=='day':
            uploaded=manifest.get('uploaded_reference',{})
            series=uploaded.get('indices',{}).get(code)
            if series:
                base=Path(uploaded['root']).resolve()
                path=(base/series['path']).resolve()
                if not path.is_relative_to(base):
                    raise ValueError('补充指数路径超出数据目录')
                return pd.read_parquet(path)

        auxiliary=manifest.get('auxiliary',{})
        if freq!='day' or code not in auxiliary.get('daily_instruments',[]):return pd.DataFrame()
        reference=Path(auxiliary['root']);calendar=pd.DatetimeIndex(pd.to_datetime((reference/'calendars/day.txt').read_text().splitlines()));columns={}
        for path in (reference/'features'/code.lower()).glob('*.day.bin'):
            values=np.fromfile(path,dtype='<f4')
            if len(values)>1:
                start=int(values[0]);columns[path.name.split('.')[0]]=pd.Series(values[1:],index=calendar[start:start+len(values)-1])
        return pd.DataFrame(columns)

    def feature(self,instrument,field,start_index,end_index,freq):
        freq={'1day':'day','1d':'day'}.get(str(freq).lower(),str(freq).lower())
        if freq not in ['1min','5min','day']:raise ValueError('分钟历史源仅支持1min、5min和day')
        root,manifest,calendars=self._root(freq);calendar=calendars[freq];code=str(instrument).upper();field=str(field).lstrip('$').lower()
        if end_index<0 or start_index>=len(calendar):return pd.Series(dtype=np.float32)
        start_index=max(0,int(start_index));end_index=min(len(calendar)-1,int(end_index))
        first,last=calendar[start_index].year,calendar[end_index].year
        is_index = code in manifest.get('auxiliary',{}).get('daily_instruments',[]) or code in manifest.get('uploaded_reference',{}).get('indices',{})
        key=(root,code,freq,first,last)
        if key not in self._frames:
            if is_index:frame=self._auxiliary(root,manifest,code,freq)
            else:
                years=[self._year(root,manifest,code,y,freq) for y in range(first,last+1)];years=[f for f in years if not f.empty]
                frame=pd.concat(years).sort_index() if years else pd.DataFrame()
            if not frame.empty:
                indices=calendar.get_indexer(frame.index)
                if (indices<0).any() and not is_index:raise ValueError('源时间戳不在已发布日历中，请重建索引')
                frame=frame.loc[indices>=0].copy();frame.index=indices[indices>=0]
            self._frames[key]=frame
            while len(self._frames)>2:self._frames.popitem(last=False)
        else:self._frames.move_to_end(key)
        frame=self._frames[key]
        if field in ['prev_close','change'] and field not in frame.columns and not is_index:
            years=[self._year(root,manifest,code,y,'day') for y in range(first-1,last+1)]
            years=[f for f in years if not f.empty]
            if years:
                daily=pd.concat(years).sort_index().reindex(calendars['day'])
                no_trades=(daily.quality.fillna(0).astype(int) & NO_TRADES) != 0
                closes=daily['close'];barriers=closes.isna() & ~no_trades
                previous=closes.groupby(barriers.cumsum()).ffill().shift(1)
                times=calendar.take(frame.index)
                reference=previous.reindex(times.normalize()).to_numpy()
                frame['prev_close']=np.where(np.isfinite(reference)&(reference>0),reference,0.)
                frame['change']=frame['close']/frame['prev_close'].replace(0,np.nan)-1
        if field not in frame.columns:return pd.Series(dtype=np.float32)
        return frame[field].loc[start_index:end_index].astype(np.float32)





