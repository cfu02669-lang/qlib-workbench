"""Immutable data admission receipts; effective-date research is not vintage PIT certification."""
from pathlib import Path
import datetime
import hashlib
import json
import re
import tempfile
import os
from functools import lru_cache

import numpy as np
import pandas as pd
from filelock import FileLock
from storage import atomic_json

ROOT=Path(__file__).resolve().parent
_DEEP_VERIFIED=set()
POLICY_VERSION='bigquant-research-safety-v1'
ALIASES=[
 {'old':'SZ000022','canonical':'SZ001872','effective':'2018-12-26','evidence':'https://static.cninfo.com.cn/finalpage/2018-12-26/1205690369.PDF'},
 {'old':'SZ000043','canonical':'SZ001914','effective':'2019-12-16','evidence':'https://static.cninfo.com.cn/finalpage/2021-08-17/1210760802.PDF'},
 {'old':'SH601313','canonical':'SH601360','effective':'2018-02-28','evidence':'https://www.sse.com.cn/disclosure/fund/announcement/c/2018-03-28/510290_2017_n.pdf'},
]


def _sha(path):
    with Path(path).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


def _file(path):
    path=Path(path).resolve();stat=path.stat()
    return {'path':str(path),'sha256':_sha(path),'size':stat.st_size,'mtime_ns':stat.st_mtime_ns}


@lru_cache(maxsize=8192)
def _checked_digest(path,size,mtime,ctime):
    return _sha(path)


def _change_token(path,stat):
    if os.name!='nt':return stat.st_ctime_ns
    # On Python 3.11 Windows st_ctime is creation time. NTFS ChangeTime is the
    # metadata mutation clock and changes even if LastWriteTime is restored.
    import ctypes,msvcrt
    class Basic(ctypes.Structure):
        _fields_=[('CreationTime',ctypes.c_int64),('LastAccessTime',ctypes.c_int64),('LastWriteTime',ctypes.c_int64),('ChangeTime',ctypes.c_int64),('FileAttributes',ctypes.c_uint32)]
    fd=os.open(str(path),os.O_RDONLY|os.O_BINARY)
    try:
        info=Basic();api=ctypes.windll.kernel32.GetFileInformationByHandleEx
        api.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_void_p,ctypes.c_uint32];api.restype=ctypes.c_int
        if api(msvcrt.get_osfhandle(fd),0,ctypes.byref(info),ctypes.sizeof(info)):return int(info.ChangeTime)
        return None
    finally:os.close(fd)


def verify_file(record):
    path=Path(record['path']);stat=path.stat()
    if stat.st_size!=record['size'] or stat.st_mtime_ns!=record['mtime_ns']:
        raise ValueError('数据安全校验失败，文件已变动：'+path.name)
    token=_change_token(path,stat)
    digest=_sha(path) if token is None else _checked_digest(str(path),stat.st_size,stat.st_mtime_ns,token)
    if digest!=record['sha256']:raise ValueError('数据安全SHA256不一致：'+path.name)


def _source(provider):
    provider=Path(provider).resolve();marker=provider/'source.json'
    return provider,json.loads(marker.read_text(encoding='utf-8'))


def _base():return ROOT/'data/bigquant_safety'


def safety_registry(provider=None,required=True):
    marker=_base()/'current.json'
    if not marker.exists():
        if required:raise ValueError('BigQuant安全旁路尚未发布，请运行utilities/build_bigquant_safety.py')
        return None
    current=json.loads(marker.read_text(encoding='utf-8'));path=(_base()/current['registry']).resolve()
    if not path.is_relative_to(_base().resolve()) or _sha(path)!=current['sha256']:
        raise ValueError('数据安全注册表或发布指针损坏')
    registry=json.loads(path.read_text(encoding='utf-8'))
    if registry.get('policy_version')!=POLICY_VERSION:raise ValueError('数据安全策略版本不匹配')
    if provider is not None:
        p,source=_source(provider)
        if source.get('bigquant_reference',{}).get('release')!=registry['source_release']:
            raise ValueError('BigQuant安全注册表与数据版本不匹配')
    registry['_directory']=str(path.parent)
    return registry


def verify_registered_file(path,provider=None):
    registry=safety_registry(provider);path=str(Path(path).resolve())
    record=registry['files'].get(path)
    if record is None:raise ValueError('文件未进入安全发布清单：'+Path(path).name)
    verify_file(record)
    return registry


def validate_safety_registry(provider,deep=False):
    p,source=_source(provider)
    if not source.get('bigquant_reference'):return {'status':'not_applicable','formal_pit_certified':False}
    registry=safety_registry(provider)
    records=registry['files']
    if source.get('database_id')=='bigquant':
        critical=[p/'source.json',p/'calendars/day.txt',*(p/'instruments').glob('*.txt')]
        for path in critical:
            record=records.get(str(path.resolve()))
            if not record:raise ValueError('数据入口未进入安全校验：'+path.name)
            verify_file(record)
    catalog=Path(source['bigquant_reference']['root'])/source['bigquant_reference']['manifest']
    verify_file(records[str(catalog.resolve())])
    key=(registry['source_release'],registry['_directory'],_sha(Path(registry['_directory'])/'registry.json'))
    if deep and key not in _DEEP_VERIFIED:
        for record in records.values():verify_file(record)
        _DEEP_VERIFIED.add(key)
    return {'status':'verified_immutable_research_snapshot','policy_version':POLICY_VERSION,
            'source_release':registry['source_release'],'canonical_price_policy':registry['canonical_price_policy'],
            'quarantined_adjusted_rows':registry['quarantine']['rows'],'source_gap_status':registry.get('source_gap_status',{}),'formal_pit_certified':False,
            'certification':'research_not_certified','registry_sha256':_sha(Path(registry['_directory'])/'registry.json')}


def research_contract(provider):
    from data_access import source_status
    status=source_status(provider)
    if status.get('bigquant_reference'):return validate_safety_registry(provider)
    return {'status':'legacy_research_snapshot','formal_pit_certified':False,'certification':'research_not_certified'}


def _normalize(code):
    code=str(code).strip().upper()
    if re.fullmatch(r'\d{6}\.(SH|SZ|BJ)',code):code=code[-2:]+code[:6]
    if not re.fullmatch(r'(SH|SZ|BJ)\d{6}',code):raise ValueError('证券代码格式无效')
    return code


def reject_retired_alias(symbol):
    """Direct storage reads must not silently return empty for archived old tickers."""
    text=str(symbol).strip().upper()
    alias=next((row for row in ALIASES if text in (row['old'],row['old'][2:]+'.'+row['old'][:2],row['old'][2:])),None)
    if alias:raise ValueError('历史旧代码'+text+'在此库归档为'+alias['canonical']+'；请先用resolve_symbol_as_of按交易日映射，或使用read_bigquant_as_of，不可按旧代码静默联接')


def resolve_symbol_as_of(symbol,as_of):
    """Storage identity plus legally effective code; neither uses later company attributes."""
    code=_normalize(symbol);day=pd.Timestamp(as_of).date().isoformat()
    alias=next((row for row in ALIASES if code in (row['old'],row['canonical'])),None)
    if not alias:return {'canonical':code,'historical':code,'as_of':day}
    return {'canonical':alias['canonical'],'historical':alias['old'] if day<alias['effective'] else alias['canonical'],
            'as_of':day,'code_change_date':alias['effective'],'evidence':alias['evidence']}


def quarantine_adjusted(frame,provider):
    if frame.empty:return frame
    registry=safety_registry(provider);file=registry['quarantine']['file'];path=Path(registry['_directory'])/file
    verify_file(registry['artifacts'][file])
    keys=pd.read_parquet(path,columns=['date','instrument'])
    affected=pd.MultiIndex.from_frame(frame[['date','instrument']]).isin(pd.MultiIndex.from_frame(keys))
    if affected.any():
        raise ValueError(f'导出复权表含{int(affected.sum())}条已隔离口径差异；请使用read_bigquant_adjusted_daily或显式raw_audit=True核对原始证据')
    return frame


def validate_reference_segments(provider,segments,market=None,benchmark=None):
    """Check every requested train/valid/test/holdout window, not just test."""
    from data_access import validate_reference_range,source_status
    status=source_status(provider);meta=status.get('bigquant_reference',{}).get('memberships',{}).get(market)
    if status.get('bigquant_reference'):validate_safety_registry(provider)
    result={}
    for name,pair in segments.items():
        if not pair:continue
        a,b=[pd.Timestamp(x).date().isoformat() for x in pair]
        if a>b:raise ValueError(name+'日期顺序错误')
        try:
            validate_reference_range(provider,b,market,benchmark,start=a)
            if meta:
                verify_registered_file(meta['path'],provider)
                data=pd.read_parquet(meta['path'],filters=[('date','>=',pd.Timestamp(a)),('date','<=',pd.Timestamp(b))])
                if data.duplicated(['date','member_code']).any():raise ValueError('历史成分快照重复')
                calendar=pd.DatetimeIndex(pd.to_datetime((Path(provider)/'calendars/day.txt').read_text().splitlines()))
                wanted=calendar[(calendar>=a)&(calendar<=b)]
                counts=data.groupby('date').size().reindex(wanted,fill_value=0)
                bad=counts[counts.ne(meta['expected_members'])]
                if len(bad):raise ValueError('历史成分快照缺失或数量异常：'+','.join(str(d)[:10] for d in bad.index[:10]))
            result[name]={'first':a,'last':b,'status':'passed'}
        except ValueError as error:raise ValueError(name+'区间：'+str(error)) from error
    return result


def build_registry(provider=None):
    """Hash source files and publish admission sidecars; never rewrite source prices."""
    from subdatabases import database
    provider=provider or database('bigquant')['provider'];p,source=_source(provider)
    if source.get('database_id')!='bigquant':raise ValueError('安全旁路只从BigQuant独立库构建')
    if not p.is_relative_to((ROOT/'data').resolve()):raise ValueError('数据目录不在项目内')
    ref=source['bigquant_reference'];catalog_path=Path(ref['root'])/ref['manifest'];catalog=json.loads(catalog_path.read_text(encoding='utf-8'))
    base=_base();base.mkdir(parents=True,exist_ok=True)
    with FileLock(str(base/'build.lock')):
        files={}
        def register(path,expected_sha=None):
            path=Path(path).resolve()
            if not path.is_relative_to((ROOT/'data').resolve()):raise ValueError('数据文件路径越界')
            name=str(path)
            if name not in files:files[name]=_file(path)
            if expected_sha and files[name]['sha256']!=expected_sha:raise ValueError('供应商SHA256不一致：'+path.name)
        register(catalog_path);register(p/'source.json');register(p/'raw_manifest.json');register(p/'calendars/day.txt')
        for path in (p/'instruments').glob('*.txt'):register(path)
        for info in source['uploaded_reference']['indices'].values():register(p/info['path'])
        for info in source['bigquant_reference']['memberships'].values():register(info['path'])
        for info in source['partitions'].values():register(info['path'])
        for path in (base/'official_notices').glob('*'):
            if path.is_file():register(path)
        for name,info in catalog['tables'].items():
            if info['verification']!='all_partition_hashes_and_row_counts_verified':continue
            for part in info['parts']:register(part['path'],part.get('sha256'))
        release_id=hashlib.sha256(json.dumps({'policy':POLICY_VERSION,'builder_sha256':_sha(__file__),'files':files},sort_keys=True).encode()).hexdigest()[:20]
        release=base/'releases'/release_id;release.mkdir(parents=True,exist_ok=True)
        if (release/'registry.json').exists():
            registry_path=release/'registry.json';atomic_json(base/'current.json',{'registry':str(registry_path.relative_to(base)),'sha256':_sha(registry_path)})
            return validate_safety_registry(p,deep=True)
        keys=[]
        for year,part in source['partitions'].items():
            q=pd.read_parquet(part['path'],columns=['day','instrument','open','high','low','close','volume','amount','existing_factor']);parts=catalog['tables']['cn_stock_bar1d']['parts']
            rawparts=catalog['tables']['cn_stock_real_bar1d']['parts']
            raw=pd.concat([pd.read_parquet(r['path'],columns=['date','instrument','open','high','low','close','volume','amount','adjust_factor']) for r in rawparts if r['rows'] and r.get('actual_first','9999')[:4]<=year<=r.get('actual_last','0000')[:4]],ignore_index=True)
            raw['day']=raw.date.dt.strftime('%Y-%m-%d');raw=raw.rename(columns={'adjust_factor':'existing_factor'})
            numeric=['open','high','low','close','volume','amount','existing_factor']
            pair=q.merge(raw,on=['day','instrument'],suffixes=('_active','_source'),validate='one_to_one')
            if len(pair)!=len(q) or len(pair)!=len(raw) or not np.isclose(pair[[f+'_active' for f in numeric]],pair[[f+'_source' for f in numeric]],rtol=1e-12,atol=1e-9,equal_nan=True).all():
                raise ValueError('当前子库与规范不复权源不一致，拒绝发布：'+year)
            del pair,raw
            vendor=pd.concat([pd.read_parquet(part['path'],columns=['date','instrument','close']) for part in parts if part['rows'] and part.get('actual_first','9999')[:4]<=year<=part.get('actual_last','0000')[:4]],ignore_index=True)
            vendor['day']=vendor.date.dt.strftime('%Y-%m-%d');joined=q.merge(vendor,on=['day','instrument'],suffixes=('_raw','_adjusted'),validate='one_to_one')
            bad=~np.isclose(joined.close_raw*joined.existing_factor,joined.close_adjusted,rtol=1e-6,atol=1e-5,equal_nan=True)
            keys.append(joined.loc[bad,['date','instrument']])
        quarantine=pd.concat(keys,ignore_index=True).drop_duplicates();quarantine.to_parquet(release/'adjusted_quarantine.parquet',index=False)
        contract={'schema_version':1,'allowed_ml_inputs':['open','high','low','close','volume','amount','vwap'],
            'canonical_price_policy':'cn_stock_real_bar1d raw OHLC * same-row adjust_factor; volume / same-row factor',
            'blocked_snapshot_fields':['delist_date','name','used_name','industry','special_treatment'],
            'requires_asof_projection':['cn_stock_basic_info','cn_stock_st'],'formal_pit_certified':False,
            'certification':'research_not_certified','aliases':ALIASES,'incomplete_membership_policy':'reject_all_segments_no_invention'}
        atomic_json(release/'contract.json',contract)
        gaps={'status':'quarantined_pending_effective_membership_evidence','count_deviation_dates':sum(len(info.get('incomplete_dates',{})) for info in ref['memberships'].values()),'by_market':{market:info.get('incomplete_dates',{}) for market,info in ref['memberships'].items()},'interpretation':'Count deviations may include legitimate merger vacancies; not assumed erroneous rows. No replacement is invented. All affected research windows are rejected.','weight_crosscheck':'Weights contain nominal full counts but can retain merged/delisted names; CSI300weights600005 conflicts withlegacy600549. Weight counts alone cannot admit repairs.','official_review':'SSE20170209 confirmsFeb14 related-index adjustment, attachment onlyShanghaiindices notCSI300; SSE20181217 confirmsSinotrans replacement effective onnewlisting, notold delisting.'}
        atomic_json(release/'membership_gaps.json',gaps)
        artifacts={name:_file(release/name) for name in ['adjusted_quarantine.parquet','contract.json','membership_gaps.json']}
        registry={'schema_version':1,'policy_version':POLICY_VERSION,'source_release':ref['release'],
            'provider':str(p),'canonical_price_policy':contract['canonical_price_policy'],'created_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'files':files,'artifacts':artifacts,'quarantine':{'table':'cn_stock_bar1d','file':'adjusted_quarantine.parquet','rows':len(quarantine)},
            'formal_pit_certified':False,'source_vintage_verified':False,'aliases':ALIASES,'source_gap_status':gaps,'builder_sha256':_sha(__file__),'active_raw_values_verified':True}
        for record in files.values():verify_file(record)
        atomic_json(release/'registry.json',registry);registry_path=release/'registry.json'
        atomic_json(base/'current.json',{'registry':str(registry_path.relative_to(base)),'sha256':_sha(registry_path)})
        return validate_safety_registry(p,deep=True)
