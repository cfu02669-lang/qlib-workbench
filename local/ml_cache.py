"""Local, source-bound feature cache; model fits and evaluations are never cached."""
from pathlib import Path
from copy import deepcopy
from importlib.metadata import version
import hashlib,json,os,pickle,tempfile,time
from filelock import FileLock
from storage import atomic_json

ROOT=Path(__file__).resolve().parent
CACHE=ROOT/'data/ml_dataset_cache'

def digest(path):
    with Path(path).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()

def identity(cfg):
    provider=Path(cfg['qlib_init']['provider_uri']).resolve()
    files=[provider/'source.json',provider/'calendars/day.txt',*sorted((provider/'instruments').glob('*.txt'))]
    marker=provider/'source.json'
    if not marker.exists():return None
    source=json.loads(marker.read_text('utf-8'))
    if source.get('feature_provider',{}).get('class')!='DailyFeatureProvider':return None
    files += [Path(v['path']) for v in source.get('partitions',{}).values()]
    files += [ROOT/name for name in ('ml_cache.py','daily_source.py','minute_source.py','ml_registry.py','ml_governance.py','data_access.py','data_safety.py')]
    import inspect
    from qlib.contrib.data.handler import Alpha158
    from qlib.contrib.data.loader import Alpha158DL
    from qlib.data.dataset.processor import RobustZScoreNorm
    files += [Path(inspect.getfile(cls)) for cls in (Alpha158,Alpha158DL,RobustZScoreNorm)]
    signatures={str(p.resolve()):digest(p) for p in files}
    return {'schema':1,'provider':str(provider),'dataset':deepcopy(cfg['task']['dataset']),
            'runtime':{name:version(name) for name in ('pyqlib','numpy','pandas')},'files':signatures}

def load_or_build(cfg,builder,progress,cache_root=None):
    started=time.monotonic();progress('data_check','核对样本缓存','校验数据、因子、股票池和训练区间')
    contract=identity(cfg)
    if contract is None:
        progress('features','生成特征样本','当前数据提供器不使用磁盘样本缓存')
        return builder(),{'hit':False,'supported':False}
    key=hashlib.sha256(json.dumps(contract,sort_keys=True).encode()).hexdigest()
    root=Path(cache_root or CACHE).resolve();folder=root/key;folder.mkdir(parents=True,exist_ok=True)
    payload=folder/'dataset.pkl';manifest=folder/'manifest.json'
    with FileLock(str(folder/'build.lock'),timeout=600):
        if payload.exists() and manifest.exists():
            progress('cache_load','读取已缓存样本','复用已校验的基础特征；模型仍重新训练')
            try:
                record=json.loads(manifest.read_text('utf-8'))
                if record.get('identity')!=contract or record.get('sha256')!=digest(payload):raise ValueError('样本缓存校验不一致')
                with payload.open('rb') as stream:dataset=pickle.load(stream)
                from ml_runner import dataset_contract
                if dataset_contract(dataset._workbench_dataset_config)!=dataset_contract(cfg['task']['dataset']):raise ValueError('缓存处理器不匹配')
                # Verify actual data survived serialization, including labels.
                for segment in ('train','valid','test'):
                    data=dataset.prepare(segment,col_set=['feature','label'],data_key='learn')
                    if len(data)!=record['rows'][segment]:raise ValueError('缓存样本行数不一致')
                return dataset,{'hit':True,'key':key,'sha256':record['sha256'],'seconds':time.monotonic()-started}
            except (OSError,ValueError,KeyError,AttributeError,EOFError,pickle.UnpicklingError) as error:
                progress('features','重建无效缓存',str(error))
        progress('features','读取行情并计算因子','首次生成此数据与时间范围的样本，后续相同样本可复用')
        frozen=deepcopy(cfg['task']['dataset']);dataset=builder();dataset._workbench_dataset_config=frozen
        dataset.config(dump_all=True,recursive=True)
        fd,name=tempfile.mkstemp(prefix='dataset-',suffix='.tmp',dir=folder)
        try:
            with os.fdopen(fd,'wb') as stream:pickle.dump(dataset,stream,pickle.HIGHEST_PROTOCOL)
            with open(name,'rb') as stream:restored=pickle.load(stream)
            rows={s:len(restored.prepare(s,col_set=['feature','label'],data_key='learn')) for s in ('train','valid','test')}
            if any(v==0 for v in rows.values()):raise ValueError('生成的样本为空')
            # The cache must not be published if a source changed while computing.
            if identity(cfg)!=contract:raise ValueError('样本生成期间数据或代码发生变化，请重新运行')
            sha=digest(name);os.replace(name,payload)
            atomic_json(manifest,{'identity':contract,'sha256':sha,'rows':rows})
        finally:Path(name).unlink(missing_ok=True)
        progress('cache_saved','样本缓存已保存','后续相同因子、股票池和时间范围可直接复用')
        return dataset,{'hit':False,'key':key,'sha256':sha,'seconds':time.monotonic()-started}
