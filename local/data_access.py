"""Resolve native and versioned local Qlib data sources."""
from pathlib import Path
import json
ROOT=Path(__file__).resolve().parent

def active_provider():
    import yaml
    return yaml.safe_load((ROOT/'workflow.yaml').read_text(encoding='utf-8'))['qlib_init']['provider_uri']

def init_kwargs(provider,**extra):
    p=Path(provider);p=(ROOT/p).resolve() if not p.is_absolute() else p.resolve()
    if not p.is_dir():raise ValueError('数据目录不存在，请选择当前独立日线库 data/cn_day_history')
    options={'provider_uri':str(p),'region':'cn','kernels':1,'expression_cache':None,'dataset_cache':None,**extra}
    marker=p/'source.json'
    if (p/'IMPORTING').exists() or ((p/'catalog.sqlite').exists() and not marker.exists()):raise ValueError('历史分钟索引尚未完成，请等待构建结束')
    if marker.exists():
        m=json.loads(marker.read_text(encoding='utf-8'))
        if m.get('status')!='ready':raise ValueError('历史分钟索引尚未完成')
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


def read_bigquant_table(table, *, columns=None, filters=None, start=None, end=None, provider=None):
    """Read verified source Parquets with partition pruning; ML factor tables deferred."""
    import pandas as pd
    root,catalog=bigquant_catalog(provider)
    info=catalog['tables'].get(table)
    if info is None:
        raise ValueError('未知 BigQuant 表：'+str(table))
    if info['verification']!='all_partition_hashes_and_row_counts_verified':
        raise ValueError('机器学习因子表暂只登记，尚未解压接入')
    selected=[];query=list(filters or [])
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
        selected.append(pd.read_parquet(path,columns=columns,filters=query or None))
    return pd.concat(selected,ignore_index=True) if selected else pd.DataFrame(columns=columns or info['columns'])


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
    frame=pd.read_parquet(path,filters=[('date','=',pd.Timestamp(day))])
    if frame.duplicated(['date','member_code']).any() or len(frame)!=count:
        raise ValueError('该日期成分快照缺失、不完整或重复：'+day)
    return sorted(c[-2:]+c[:6] for c in frame.member_code)
