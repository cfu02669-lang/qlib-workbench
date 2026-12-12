"""Resolve native and versioned local Qlib data sources."""
from pathlib import Path
import json
ROOT=Path(__file__).resolve().parent

def active_provider():
    import yaml
    return yaml.safe_load((ROOT/'workflow.yaml').read_text(encoding='utf-8'))['qlib_init']['provider_uri']

def init_kwargs(provider, *, deep_verify=True, **extra):
    p=Path(provider);p=(ROOT/p).resolve() if not p.is_absolute() else p.resolve()
    if not p.is_dir():raise ValueError('数据目录不存在，请选择当前独立日线库 data/cn_day_history')
    options={'provider_uri':str(p),'region':'cn','kernels':1,'expression_cache':None,'dataset_cache':None,**extra}
    marker=p/'source.json'
    if (p/'IMPORTING').exists() or ((p/'catalog.sqlite').exists() and not marker.exists()):raise ValueError('历史分钟索引尚未完成，请等待构建结束')
    if marker.exists():
        m=json.loads(marker.read_text(encoding='utf-8'))
        if m.get('status')!='ready':raise ValueError('历史分钟索引尚未完成')
        if m.get('bigquant_reference'):
            from data_safety import validate_safety_registry
            validate_safety_registry(p,deep=deep_verify)
        options['feature_provider']=m['feature_provider']
    return options

def source_status(provider=None):
    provider=provider or active_provider();p=Path(provider);p=(ROOT/p).resolve() if not p.is_absolute() else p.resolve()
    marker=p/'source.json'
    if marker.exists():return {**json.loads(marker.read_text(encoding='utf-8')),'provider':str(p)}
    return {'provider':str(p),'status':'native','source_root':str(p)}


def validate_reference_range(provider,end,market=None,benchmark=None,start=None):
    status=source_status(provider)
    admitted=status.get('bigquant_reference',{}).get('memberships',{}).get(market)
    membership=admitted or status.get('downloaded_reference',{}).get('membership',{})
    if admitted:
        membership={**admitted,'market':market}
    if market and market==membership.get('market'):
        if start is None or str(start)[:10]<membership['first_day'] or str(end)[:10]>membership['last_day']:
            raise ValueError(f"股票池 {market} 仅覆盖 {membership['first_day']} 至 {membership['last_day']}，请明确选择覆盖范围内的区间。")
        incomplete=[day for day in membership.get('incomplete_dates',{}) if str(start)[:10]<=day<=str(end)[:10]]
        if incomplete:
            raise ValueError('历史成分快照数量异常：'+', '.join(incomplete[:10]))
    aux=status.get('auxiliary',{})
    series=status.get('uploaded_reference',{}).get('indices',{}).get(benchmark)
    if series and (str(end)[:10]>series['last_day'] or (start is not None and str(start)[:10]<series['first_day'])):
        raise ValueError(f"基准 {benchmark} 的日线覆盖 {series['first_day']} 至 {series['last_day']}，请选择覆盖范围内的日期。")
    if not aux or str(end)[:10]<=aux['last_day']:
        return
    if market==aux.get('membership') and not admitted:
        raise ValueError(f"历史沪深300成分参考只到 {aux['last_day']}，请缩短区间或选择其他股票池。")
    if not series and benchmark in aux.get('daily_instruments',[]):
        raise ValueError(f"基准 {benchmark} 的参考行情只到 {aux['last_day']}，请缩短区间或选择其他基准。")



def validate_catalog(root,manifest):
    import sqlite3
    root=Path(root);source=Path(manifest['source_root'])
    con=sqlite3.connect(f'file:{(root/"catalog.sqlite").as_posix()}?mode=ro',uri=True)
    try:rows=con.execute('SELECT path,size,mtime_ns FROM sources').fetchall()
    finally:con.close()
    for relative,size,mtime in rows:
        path=(source/relative).resolve()
        if not path.is_relative_to(source.resolve()):raise ValueError('数据源索引路径越界')
        stat=path.stat()
        if (stat.st_size,stat.st_mtime_ns)!=(size,mtime):raise ValueError('历史CSV已变动，需要重建分钟索引：'+relative)
    current=sum(1 for directory in source.iterdir() if directory.is_dir() and directory.name.isdigit() for _ in directory.glob('*.csv'))
    if current!=len(rows):raise ValueError('分钟源文件数量已变化，请重建索引后再运行')


def read_uploaded_table(source, table, *, columns=None, filters=None, provider=None):
    """Read a vendor table with the source field names and original codes."""
    import pandas as pd

    reference=source_status(provider).get('uploaded_reference')
    if not reference:
        raise ValueError('当前行情库没有上传数据的补充表')
    if source not in ('csmar','cnrds') or not table.isidentifier():
        raise ValueError('未知数据供应商或表名')
    root=Path(reference['root']).resolve()
    manifest=root/source/table/'manifest.json'
    if not manifest.is_file():
        raise ValueError(f'补充表尚不可用：{source}/{table}')
    inventory=json.loads(manifest.read_text(encoding='utf-8'))
    paths=[(root/part['path']).resolve() for part in inventory]
    if not paths or any(not path.is_relative_to(root) for path in paths):
        raise ValueError('补充表路径或分片清单无效')
    return pd.concat([pd.read_parquet(path,columns=columns,filters=filters) for path in paths],ignore_index=True)


def read_integrated_daily(start, end, *, codes=None, provider=None):
    """Read the combined unadjusted day table, keeping source on every row."""
    import pandas as pd

    a,b=[pd.Timestamp(value).date().isoformat() for value in (start,end)]
    if a>b:
        raise ValueError('开始日期晚于结束日期')
    reference=source_status(provider).get('uploaded_reference')
    if not reference:
        raise ValueError('当前数据源未接入整合日线')
    root=Path(reference['root']).resolve()
    manifest=(root/reference.get('integrated_daily',{}).get('path','combined_daily/manifest.json')).resolve()
    if not manifest.is_relative_to(root):raise ValueError('整合日线清单路径越界')
    if not manifest.is_file():
        raise ValueError('整合日线尚未发布')
    paths=[(root/v['path']).resolve() for y,v in json.loads(manifest.read_text(encoding='utf-8'))['years'].items() if a[:4]<=y<=b[:4]]
    if any(not path.is_relative_to(root) for path in paths):
        raise ValueError('整合日线路径无效')
    filters=[('day','>=',a),('day','<=',b)]
    if codes:
        if source_status(provider).get('database_id')=='bigquant':
            from data_safety import reject_retired_alias
            for code in codes:reject_retired_alias(code)
        filters.append(('code','in',list(codes)))
    return pd.read_parquet(paths,filters=filters).sort_values(['day','code']).reset_index(drop=True) if paths else pd.DataFrame()





def read_downloaded_table(table, *, columns=None, filters=None, provider=None):
    """Read an immutable local-download table. Raw events/status are not PIT signals."""
    import pandas as pd
    reference=source_status(provider).get('downloaded_reference',{})
    item=reference.get('tables',{}).get(table)
    if not item:
        raise ValueError('未知新下载补充表：'+str(table))
    root=Path(reference['root']).resolve()
    path=(root/item['path']).resolve()
    if not path.is_relative_to(root):
        raise ValueError('新下载补充表路径越界')
    return pd.read_parquet(path,columns=columns,filters=filters)


def downloaded_members_as_of(day, *, provider=None):
    """Return the exact supplied CSI500 date snapshot, rejecting incomplete dates."""
    import pandas as pd
    day=pd.Timestamp(day).date().isoformat()
    validate_reference_range(provider,day,market='csi500',start=day)
    frame=read_downloaded_table('csi500_members_2018',filters=[('date','=',day)],provider=provider)
    if len(frame)!=500:
        raise ValueError('该日期没有完整的中证500成分快照：'+day)
    return sorted(code[-2:]+code[:6] for code in frame.member_code)


def downloaded_dividends_as_of(day, *, provider=None):
    """Only completed ex-date events published by this date; vendor vintage unverified."""
    import pandas as pd
    day=pd.Timestamp(day).date().isoformat()
    return read_downloaded_table('dividends_2018',filters=[('publish_date','<=',day),('ex_date','<=',day)],provider=provider)


def bigquant_catalog(provider=None):
    reference=source_status(provider).get('bigquant_reference')
    if not reference:
        raise ValueError('当前数据源尚未接入 BigQuant 导出库')
    root=Path(reference['root']).resolve()
    manifest=(root/reference['manifest']).resolve()
    if not manifest.is_relative_to(root):
        raise ValueError('BigQuant 清单路径越界')
    return root,json.loads(manifest.read_text(encoding='utf-8'))


def read_bigquant_table(table, *, columns=None, filters=None, start=None, end=None, provider=None, raw_audit=False):
    """Read verified source Parquets with partition pruning; ML factor tables deferred."""
    import pandas as pd
    root,catalog=bigquant_catalog(provider)
    from data_safety import verify_registered_file,quarantine_adjusted
    if not raw_audit and table in ('cn_stock_basic_info','cn_stock_st','cn_stock_industry'):
        raise ValueError('该静态快照含事后信息；历史研究须使用read_bigquant_as_of，原始证据核查须显式raw_audit=True')
    verify_registered_file(root/source_status(provider)['bigquant_reference']['manifest'],provider)
    info=catalog['tables'].get(table)
    if info is None:
        raise ValueError('未知 BigQuant 表：'+str(table))
    if info['verification']!='all_partition_hashes_and_row_counts_verified':
        raise ValueError('机器学习因子表暂只登记，尚未解压接入')
    selected=[];query=list(filters or [])
    projected=list(columns) if columns is not None else None
    requested=(list(dict.fromkeys(projected+['date','instrument'])) if table=='cn_stock_bar1d' and not raw_audit and projected is not None else projected)
    if start is not None or end is not None:
        if 'date' not in info['columns']:
            raise ValueError('该表为快照表，没有 date 列，不能按历史日期查询')
        if start is not None:query.append(('date','>=',pd.Timestamp(start)))
        if end is not None:query.append(('date','<=',pd.Timestamp(end)))
    for part in info['parts']:
        if not part['rows']:continue
        if start is not None and part.get('actual_last') and part['actual_last']<str(start)[:10]:continue
        if end is not None and part.get('actual_first') and part['actual_first']>str(end)[:10]:continue
        path=Path(part['path']).resolve()
        if not path.is_relative_to(root):raise ValueError('BigQuant 分区路径越界')
        stat=path.stat()
        if (stat.st_size,stat.st_mtime_ns)!=(part['size'],part['mtime_ns']):
            raise ValueError('BigQuant 分区发生变更，需要重新验收')
        verify_registered_file(path,provider)
        selected.append(pd.read_parquet(path,columns=requested,filters=query or None))
    frame=pd.concat(selected,ignore_index=True) if selected else pd.DataFrame(columns=requested or info['columns'])
    if table=='cn_stock_bar1d' and not raw_audit:frame=quarantine_adjusted(frame,provider)
    if projected is not None:frame=frame[projected]
    frame.attrs.update(research_allowed=not raw_audit,formal_pit_certified=False,source_vintage_verified=False,
        price_policy='vendor_source_audit_only' if raw_audit else 'immutable_research_snapshot',raw_audit=bool(raw_audit))
    return frame


def bigquant_members_as_of(day, market='csi1000', *, provider=None):
    import pandas as pd
    day=pd.Timestamp(day).date().isoformat()
    markets={'csi300':('000300.SH',300),'csi500':('000905.SH',500),'csi1000':('000852.SH',1000)}
    if market not in markets:raise ValueError('未知股票池')
    code,count=markets[market]
    root,_=bigquant_catalog(provider)
    info=source_status(provider).get('bigquant_reference',{}).get('memberships',{}).get(market)
    if not info or not info['first_day']<=day<=info['last_day']:
        raise ValueError('该日期不在直接成分快照覆盖范围：'+day)
    path=Path(info['path']).resolve()
    if not path.is_relative_to(root):raise ValueError('成分快照路径越界')
    from data_safety import verify_registered_file
    verify_registered_file(path,provider)
    frame=pd.read_parquet(path,filters=[('date','=',pd.Timestamp(day))])
    if frame.duplicated(['date','member_code']).any() or len(frame)!=count:
        raise ValueError('该日期成分快照缺失、不完整或重复：'+day)
    return sorted(c[-2:]+c[:6] for c in frame.member_code)



def bigquant_safety_status(provider=None):
    """Public admission summary for UI, without exposing files or pretending PIT certification."""
    from data_safety import validate_safety_registry
    status=source_status(provider)
    if not status.get('bigquant_reference'):return {'ready':False,'status':'not_applicable','source_vintage_verified':False}
    try:
        result=validate_safety_registry(status['provider'])
        return {**result,'ready':True,'quarantine_count':result['quarantined_adjusted_rows'],'source_vintage_verified':False}
    except (OSError,ValueError,KeyError) as error:
        return {'ready':False,'status':'not_ready','source_vintage_verified':False,'error':str(error)}


def validate_reference_segments(provider,segments,market=None,benchmark=None):
    from data_safety import validate_reference_segments as validate
    return validate(provider,segments,market,benchmark)


def read_bigquant_adjusted_daily(start,end,*,instruments=None,provider=None):
    """Only the registered canonical raw*same-row-factor convention, never mixed vendor factors."""
    import numpy as np
    from data_safety import validate_safety_registry,_normalize
    contract=validate_safety_registry(provider)
    query=[]
    if instruments:query=[('instrument','in',[c[2:]+'.'+c[:2] for c in map(_normalize,instruments)])]
    fields=['date','instrument','open','high','low','close','volume','amount','adjust_factor']
    frame=read_bigquant_table('cn_stock_real_bar1d',columns=fields,filters=query,start=start,end=end,provider=provider)
    factor=frame.adjust_factor
    if (~np.isfinite(factor)|factor.le(0)).any():raise ValueError('复权因子非法，禁止研究输入')
    for field in ['open','high','low','close']:frame[field]=frame[field]*factor
    frame['volume']=frame.volume/factor
    frame['vwap']=frame.amount/frame.volume.where(frame.volume.gt(0))
    frame.attrs.update(canonical_price_policy=contract['canonical_price_policy'],formal_pit_certified=False,research_allowed=True)
    return frame


def _research_cutoff(as_of):
    import re,pandas as pd
    from pit import shanghai_time
    timestamp=shanghai_time(as_of)
    # A plain trading date means its completed session; a timestamp is an actual clock cutoff.
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',str(as_of)) and timestamp<timestamp.normalize()+pd.Timedelta(hours=15):
        timestamp-=pd.Timedelta(days=1)
    return timestamp.normalize()


def read_bigquant_as_of(table,as_of,*,columns=None,instruments=None,provider=None,start=None):
    """Conservative effective-date projections; source publication vintage remains uncertified."""
    import pandas as pd
    from data_safety import _normalize,resolve_symbol_as_of,validate_safety_registry
    provider=provider or active_provider();validate_safety_registry(provider)
    cutoff=_research_cutoff(as_of);allowed={
        'cn_stock_basic_info':{'instrument','list_date'},
        'cn_stock_st':{'date','instrument','st_status','is_risk_warning'},
        'cn_stock_status':{'date','instrument','st_status','is_risk_warning','suspended','price_limit_status','exdr'},
        'cn_stock_dividend':{'date','instrument','publish_date','register_date','ex_date','bonus_rate','conversed_rate','cash_before_tax','cash_after_tax'},
        'cn_stock_allotment':{'date','instrument','publish_date','register_date','exright_date','allotment_price','allotment_rate','allotment_shares'},
        'cn_stock_industry_component':{'date','instrument','industry','industry_level1_code','industry_level2_code','industry_level3_code'},
    }
    if table not in allowed:raise ValueError('该表未通过历史研究字段准入，请使用基础行情或专门的as-of适配')
    selected=list(columns) if columns is not None else (['instrument','list_date'] if table=='cn_stock_basic_info' else sorted(allowed[table]))
    if not set(selected)<=allowed[table]:raise ValueError('请求字段缺少历史可得时点，禁止回填：'+','.join(sorted(set(selected)-allowed[table])))
    normalized=[resolve_symbol_as_of(c,cutoff)['canonical'] for c in (instruments or [])]
    query=[('instrument','in',[c[2:]+'.'+c[:2] for c in normalized])] if normalized else []
    if table=='cn_stock_basic_info':
        frame=read_bigquant_table(table,columns=['instrument','list_date'],filters=query,provider=provider,raw_audit=True)
        frame=frame.loc[frame.list_date.notna()&frame.list_date.le(cutoff)].copy()
        frame['_canonical']=frame.instrument.map(lambda code:resolve_symbol_as_of(code,cutoff)['canonical'])
        frame['_canonical_row']=frame.instrument.map(_normalize).eq(frame['_canonical'])
        frame=frame.sort_values('_canonical_row',ascending=False).drop_duplicates('_canonical').drop(columns=['_canonical','_canonical_row'])
    elif table=='cn_stock_st':
        calendar=pd.DatetimeIndex(pd.to_datetime((Path(source_status(provider)['provider'])/'calendars/day.txt').read_text().splitlines()))
        previous=calendar[calendar<=cutoff]
        frame=(read_bigquant_table('cn_stock_status',columns=sorted(allowed[table]),filters=query,start=previous[-1].date().isoformat(),end=previous[-1].date().isoformat(),provider=provider) if len(previous) else pd.DataFrame(columns=sorted(allowed[table])))
    else:
        required=set(selected)|{'date','instrument'}
        if table in ('cn_stock_dividend','cn_stock_allotment'):required|={'publish_date','ex_date' if table=='cn_stock_dividend' else 'exright_date'}
        frame=read_bigquant_table(table,columns=sorted(required),filters=query,start=start,end=cutoff.date().isoformat(),provider=provider)
        if 'publish_date' in frame:frame=frame.loc[frame.publish_date.notna()&frame.publish_date.le(cutoff)].copy()
        if table in ('cn_stock_dividend','cn_stock_allotment'):
            event='ex_date' if table=='cn_stock_dividend' else 'exright_date'
            frame=frame.loc[frame[event].notna()&frame[event].le(cutoff)].copy()
    if 'instrument' in frame:
        def historic(code):
            resolved=resolve_symbol_as_of(code,cutoff)['historical'];return resolved[2:]+'.'+resolved[:2]
        frame['instrument']=frame.instrument.map(historic)
    frame=frame[selected].reset_index(drop=True)
    frame.attrs.update(research_allowed=True,formal_pit_certified=False,source_vintage_verified=False,certification='research_not_certified',as_of_session=cutoff.date().isoformat(),projection='effective_date_only_no_future_snapshot_fields')
    return frame
