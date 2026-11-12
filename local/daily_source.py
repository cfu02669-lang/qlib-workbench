"""Qlib daily features backed by the independent integrated daily reference."""
from collections import OrderedDict
from pathlib import Path
import json

import numpy as np
import pandas as pd
from qlib.config import C
from qlib.data.data import FeatureProvider

from minute_source import clean_quotes, PRICE_FIELDS, NO_TRADES, REFERENCE_FACTOR_CONFLICT

_READ_CACHE=None

def configure_daily_read_cache(provider,codes,progress=None):
    """Optional process-local IO cache; retains normal file and price validation."""
    global _READ_CACHE
    root=Path(provider).resolve()
    _READ_CACHE={'root':root,'codes':{str(c)[2:] for c in codes},'years':{},'seen':set(),'progress':progress}


class DailyFeatureProvider(FeatureProvider):
    def __init__(self):
        self._roots={}
        self._frames=OrderedDict()

    def _root(self):
        root=Path(C.dpm.get_data_uri('day')).resolve()
        if root not in self._roots:
            manifest=json.loads((root/'source.json').read_text(encoding='utf-8'))
            if manifest.get('status')!='ready':
                raise ValueError('独立日线库尚未就绪')
            calendar=pd.DatetimeIndex(pd.to_datetime((root/'calendars/day.txt').read_text().splitlines()))
            spans={}
            for line in (root/'instruments/all.txt').read_text().splitlines():
                code,start,end=line.split('\t')
                spans[code]=(pd.Timestamp(start),pd.Timestamp(end))
            self._roots[root]=(manifest,calendar,spans)
        return root,*self._roots[root]

    cache_size=4

    def _read_parts(self,manifest,code,first,last):
        pieces=[]
        for year in range(first,last+1):
            partition=manifest['partitions'].get(str(year))
            if not partition:
                continue
            path=Path(partition['path'])
            if manifest.get('database_id')=='bigquant':
                from data_safety import verify_registered_file
                verify_registered_file(path,provider=Path(manifest['source_root']).parent)
            stat=path.stat()
            if (stat.st_size,stat.st_mtime_ns)!=(partition['size'],partition['mtime_ns']):
                raise ValueError('整合日线分区已变化，请重建日线入口')
            cache=_READ_CACHE
            if cache is not None and cache['root']==Path(manifest['source_root']).resolve().parent and code[2:] in cache['codes']:
                if year not in cache['years']:
                    print('缓存日线年度分区',year,flush=True)
                    if cache['progress']:cache['progress']('features','读取行情并计算因子',f'正在缓存{year}年行情；只读取本次股票池')
                    all_rows=pd.read_parquet(path)
                    all_rows=all_rows.loc[all_rows.code.isin(cache['codes'])&all_rows.day.between(manifest['first_day'],manifest['last_day'])]
                    cache['years'][year]=(all_rows,all_rows.groupby('code',sort=False).indices)
                all_rows,groups=cache['years'][year];locations=groups.get(code[2:])
                frame=all_rows.iloc[locations] if locations is not None else all_rows.iloc[:0]
                if code not in cache['seen']:
                    cache['seen'].add(code)
                    if cache['progress']:cache['progress']('features','读取行情并计算因子',f"已读取{len(cache['seen'])}/{len(cache['codes'])}只股票；仍在计算因子")
            else:
                frame=pd.read_parquet(path,filters=[('code','=',code[2:]),('day','>=',manifest['first_day']),
                                                  ('day','<=',manifest['last_day'])])
            if not frame.empty:
                pieces.append(frame)
        return pieces

    def _stock(self,manifest,calendar,spans,code,first,last):
        pieces=self._read_parts(manifest,code,first,last)
        if not pieces or code not in spans:
            return pd.DataFrame()
        data=pd.concat(pieces,ignore_index=True)
        data=data.loc[data.source.isin(manifest.get('price_sources',['existing']))].copy()
        if data.duplicated(['day']).any():
            raise ValueError('日线股票日期重复')
        data.index=pd.DatetimeIndex(pd.to_datetime(data.day))
        start,end=spans[code]
        data=data.loc[(data.index>=start)&(data.index<=end)]
        data=data.rename(columns={k:'raw_'+k for k in ['open','high','low','close','volume','amount']})
        data['factor']=data.existing_factor
        data=clean_quotes(data.sort_index())
        no_trades=data.raw_volume.eq(0)
        data.loc[no_trades,PRICE_FIELDS+['open','high','low','close','vwap']]=np.nan
        data.loc[no_trades,'tradable']=0.
        data.loc[no_trades,'quality']=data.loc[no_trades,'quality'].astype(int)|NO_TRADES
        conflicts=data.index.isin(pd.to_datetime(manifest.get('factor_conflicts',{}).get(code,[])))
        data.loc[conflicts,['factor','open','high','low','close','volume','vwap']]=np.nan
        data.loc[conflicts,'tradable']=0.
        data.loc[conflicts,'quality']=data.loc[conflicts,'quality'].astype(int)|REFERENCE_FACTOR_CONFLICT
        full=data.reindex(calendar)
        no_trades=(full.quality.fillna(0).astype(int)&NO_TRADES)!=0
        barrier=full.close.isna()&~no_trades
        previous=full.close.groupby(barrier.cumsum()).ffill().shift(1)
        reference=previous.reindex(data.index)
        data['prev_close']=reference.where(np.isfinite(reference)&reference.gt(0),0.)
        data['change']=data.close/data.prev_close.replace(0,np.nan)-1
        return data

    def feature(self,instrument,field,start_index,end_index,freq):
        if str(freq).lower() not in ('day','1day','1d'):
            raise ValueError('当前数据库仅支持日线；分钟数据库已停用')
        root,manifest,calendar,spans=self._root()
        if manifest.get('database_id')=='bigquant':
            from data_safety import reject_retired_alias
            reject_retired_alias(instrument)
        start=max(0,int(start_index));end=min(len(calendar)-1,int(end_index))
        if end<start:
            return pd.Series(dtype=np.float32)
        code=str(instrument).upper()
        is_index=code in manifest.get('uploaded_reference',{}).get('indices',{})
        first=max(calendar[0].year,calendar[start].year-1)
        field=str(field).lstrip('$').lower()
        with_status=field in ('suspended','st_status','price_limit_status','is_risk_warning','exdr')
        key=(root,code,first,calendar[end].year,with_status)
        if key not in self._frames:
            if is_index:
                reference=manifest['uploaded_reference']
                base=Path(reference['root']).resolve()
                path=(base/reference['indices'][code]['path']).resolve()
                if not path.is_relative_to(base):
                    raise ValueError('指数引用越界')
                if manifest.get('database_id')=='bigquant':
                    from data_safety import verify_registered_file
                    verify_registered_file(path,provider=root)
                data=pd.read_parquet(path)
            else:
                data=self._stock(manifest,calendar,spans,code,first,calendar[end].year)
                # Status snapshots are end-of-day observations. They are exposed for
                # research, without changing same-day-open execution decisions.
                extra=manifest.get('downloaded_reference',{})
                item=extra.get('tables',{}).get('stock_status_2018')
                if with_status and item and code in spans and first<=2018<=calendar[end].year:
                    base=Path(extra['root']).resolve()
                    status_path=(base/item['path']).resolve()
                    if not status_path.is_relative_to(base):
                        raise ValueError('交易状态补充表路径越界')
                    status=pd.read_parquet(status_path,filters=[('instrument','=',code[2:]+'.'+code[:2])])
                    if not status.empty:
                        status.index=pd.DatetimeIndex(pd.to_datetime(status.date))
                        if not status.index.is_unique:
                            raise ValueError('交易状态日期重复')
                        status=status.drop(columns=['date','instrument'])
                        data=data.join(status,how='outer') if not data.empty else status
                if with_status and not manifest.get('embedded_status') and manifest.get('bigquant_reference') and calendar[end].year>=2016:
                    from data_access import read_bigquant_table
                    status=read_bigquant_table('cn_stock_status',
                        filters=[('instrument','=',code[2:]+'.'+code[:2])],
                        start=f'{first}-01-01',end=f'{calendar[end].year}-12-31',provider=root)
                    if not status.empty:
                        status.index=pd.DatetimeIndex(pd.to_datetime(status.date))
                        if not status.index.is_unique:raise ValueError('BigQuant 交易状态日期重复')
                        status=status.drop(columns=['date','instrument'])
                        data=data.drop(columns=list(status.columns),errors='ignore').join(status,how='outer') if not data.empty else status

            if not data.empty:
                positions=calendar.get_indexer(data.index)
                data=data.loc[positions>=0].copy()
                data.index=positions[positions>=0]
            self._frames[key]=data
            while len(self._frames)>self.cache_size:
                self._frames.popitem(last=False)
        else:
            self._frames.move_to_end(key)
        data=self._frames[key]
        field=str(field).lstrip('$').lower()
        if field not in data:
            return pd.Series(dtype=np.float32)
        return data[field].loc[start:end].astype(np.float32)


