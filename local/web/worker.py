import os,sys,json,copy,datetime,re,importlib.util
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent;os.chdir(ROOT);sys.path.insert(0,str(ROOT))
from data_access import init_kwargs
os.environ.update(MLFLOW_ALLOW_FILE_STORE='true',MLFLOW_DISABLE_AGENT_HINT='1',GIT_CONFIG_COUNT='1',GIT_CONFIG_KEY_0='safe.directory',GIT_CONFIG_VALUE_0=str(ROOT.parent))
import yaml

from storage import atomic_json
from job_manager import managed_worker

def save(d,v):atomic_json(d/'result.json',v)

def run(kind,d):
    from experiment_tracker import ExperimentTracker
    request = json.loads((d/'request.json').read_text(encoding='utf-8'))
    tracker = ExperimentTracker()
    candidates = request.get('hypothesis_family',request.get('run_ids'))
    if kind=='strategy_validation' and request.get('mode')=='native_cost':
        candidates=['fee_x1','fee_x2','fee_x3']
    if kind=='strategy_validation' and request.get('mode')=='rd_study':
        candidates=[row['id'] for row in request['candidates']]
    if kind=='stress':candidates=['cost_x1','cost_x2','cost_x3']
    if kind=='rolling':candidates=[f'year_shift_{i}' for i in range(int(request.get('windows',3)))]
    with tracker.attempt(kind,request,run_id=d.name,candidate_ids=candidates):
        for name in ('workflow.yaml','strategy.py'):
            if (d/name).is_file():tracker.artifact(d.name,kind,'input',d/name)
        _run(kind,d)
        if (d/'result.json').is_file():
            tracker.artifact(d.name,kind,'result',d/'result.json')
            outcome=json.loads((d/'result.json').read_text(encoding='utf-8'))
            if kind=='strategy_validation' and outcome.get('mode')=='rd_shadow':
                tracker.artifact(d.name,kind,'net_returns',d/'net_returns.csv')
                tracker.record(d.name,kind,'admission',state=outcome['admission_state'],
                               checks=outcome['checks'])
            if kind=='strategy_validation' and outcome.get('mode')=='rd_study':
                for name in ('research_result.json','research_report.md','artifact_manifest.json'):
                    tracker.artifact(d.name,kind,name,d/name)
                if outcome.get('execution_status')=='failed':
                    raise RuntimeError('RD research execution failed: '+', '.join(outcome.get('failed_steps',[])))
            if outcome.get('summary'):
                tracker.record(d.name,kind,'account',settings=outcome['summary'].get('settings'),
                               run_id_ref=outcome.get('run_id'),timing=outcome['summary'].get('pit_signal_timing'))

def _run(kind,d):
    if kind=='research_review':
        from research_review import execute
        request=json.loads((d/'request.json').read_text(encoding='utf-8'))
        save(d,execute(request,d))
        return
    if kind=="maintenance":
        from workbench_maintenance import review_models
        params=json.loads((d/'request.json').read_text(encoding='utf-8'))
        save(d,review_models(params['stale_days']))
        return
    import qlib
    from qlib.data import D
    import pandas as pd,numpy as np
    v=json.loads((d/'request.json').read_text(encoding='utf-8'))
    if kind=='strategy_validation':
        from strategy_validation import execute
        save(d,execute(v,d));return
    if kind=='binance_online':
        from binance_online import execute
        result=execute(v,d);save(d,result)
        if result['phase']=='attention':raise ValueError(result.get('error') or '在线任务需要核对')
        if (d/'stop.json').exists():
            from job_manager import update_job
            update_job(d,status='cancelled')
        return
    if kind=='binance_backtest':
        from binance_futures_backtest import execute
        save(d,execute(v,d));return
    if kind=='independent':
        sys.path.insert(0,str(ROOT))
        from run_dual_ma import execute
        params=dict(v);params.pop('code',None)
        out=ROOT/'results'/v.get('database_id','historical')/('dual_ma_'+datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
        summary=execute(params,str(d/'strategy.py'),str(out))
        save(d,{'run_id':'local:'+out.name,'summary':summary});return
    if kind=='import':
        from job_config import inside
        source=inside(v['source']);freq=v.get('freq','day');assert freq in ['day','1min','5min']
        name=v.get('name','imported');assert re.fullmatch('[A-Za-z0-9_-]{1,40}',name),'数据集名称请用英文数字'
        out=ROOT/'data'/name;assert not out.exists(),'目标已存在，请换名称，禁止覆盖数据'
        stage=d/'csv';stage.mkdir();mapping=v['mapping'];assert v.get('adjustment') in ['raw','factor'],'请选择复权方式'
        files=sorted(source.glob('*.csv')) if source.is_dir() else [source];assert files,'未找到CSV'
        count=0;missing=0
        out.mkdir();(out/'IMPORTING').write_text('incomplete')
        for f in files:
            for chunk in pd.read_csv(f,encoding=v.get('encoding','utf-8-sig'),chunksize=100000):
                x=pd.DataFrame({k:chunk[col] for k,col in mapping.items() if col})
                needed=['symbol','date','open','high','low','close','volume'];assert all(k in x for k in needed),'字段映射缺少必要字段'
                x['symbol']=x.symbol.astype(str).str.upper().map(lambda a: a.split('.')[1]+a.split('.')[0] if '.' in a else a)
                assert x.symbol.str.fullmatch('[A-Z]{2}[0-9]{6}').all(),'股票代码须为000001.SZ或SZ000001格式'
                x['date']=pd.to_datetime(x.date.astype(str),errors='coerce')
                if freq=='day':x['date']=x.date.dt.normalize()
                for k in ['open','high','low','close','volume','amount','factor']:
                    if k in x:x[k]=pd.to_numeric(x[k],errors='coerce')
                bad=x[needed].isna().any(axis=1)|(x.close<=0)|(x.volume<0)|(x.high<x.low)
                missing+=int(bad.sum());assert not bad.any(),f'{f.name}含{bad.sum()}条缺失或非法数据，请先清洗'
                for symbol,g in x.groupby('symbol'):
                    dest=stage/(symbol+'.csv');g.to_csv(dest,mode='a',index=False,header=not dest.exists())
                count+=len(x)
            print('读取',f.name,'累计',count,'行',flush=True)
        for f in stage.glob('*.csv'):
            x=pd.read_csv(f).sort_values('date');assert not x.date.duplicated().any(),f'{f.stem}存在重复时间戳'
            if v['adjustment']=='factor':
                assert 'factor' in x and x.factor.notna().all() and (x.factor>0).all(),'复权因子必须完整且大于0'
                factor=x.factor/x.factor.iloc[0]
                for k in ['open','high','low','close']:x[k]*=factor
                x['volume']/=factor;x['factor']=factor
            else:x['factor']=1.0
            if 'amount' in x:x['vwap']=x.amount.div(x.volume.replace(0,np.nan))
            else:x['vwap']=x.close
            x.to_csv(f,index=False)
        sys.path.insert(0,str(ROOT.parent/'scripts'));import dump_bin as module
        module.DumpDataAll(data_path=str(stage),qlib_dir=str(out),freq=freq,max_workers=1,include_fields='open,high,low,close,volume,vwap,factor',date_field_name='date',symbol_field_name='symbol').dump()
        (out/'IMPORTING').unlink();save(d,{'dataset':str(out),'freq':freq,'rows':count,'stocks':len(list(stage.glob('*.csv'))),'invalid':missing,'adjustment':v['adjustment'],'note':'导入只生成all股票池；指数、时点成分与停牌规则需另行准备。5min用于数据查询，当前Alpha158模板仅支持日线。'});return
    if kind=='query':
        from job_config import inside
        provider=inside(v['provider']);freq=v.get('freq','day');assert freq in ['day','1min','5min']
        fields=v.get('fields',['$close','$volume']);assert all(f in ['$open','$high','$low','$close','$volume','$vwap','$factor'] for f in fields)
        stocks=[s.strip().upper() for s in v['symbols'].split(',')];assert 1<=len(stocks)<=10 and all(re.fullmatch('[A-Z]{2}[0-9]{6}',s) for s in stocks),'最多查询10只股票，使用SZ000001格式'
        qlib.init(**init_kwargs(provider))
        end=v['end']
        if freq!='day' and re.fullmatch(r'\d{4}-\d{2}-\d{2}',end):end=(pd.Timestamp(end)+pd.Timedelta(days=1)-pd.Timedelta(seconds=1)).isoformat()
        assert len(D.calendar(start_time=v['start'],end_time=end,freq=freq))*len(stocks)<=100000,'查询范围过大，请缩短日期或减少股票'
        frame=D.features(stocks,fields,start_time=v['start'],end_time=end,freq=freq);assert len(frame)<=100000,'查询范围过大'
        frame.to_csv(d/'query.csv',encoding='utf-8-sig');save(d,{'rows':len(frame),'missing':int(frame.isna().sum().sum()),'sample':json.loads(frame.head(100).reset_index().to_json(orient='records',date_format='iso')),'csv':str(d/'query.csv')});return
    cfg=yaml.safe_load((d/'workflow.yaml').read_text(encoding='utf-8'))
    if not cfg.get('ml_model_id'):
        from ml_registry import parameters,compose,MODELS
        native=cfg['task']['model']['kwargs']
        names={f['key'] for f in MODELS['lightgbm']['fields']}
        cfg['ml_model_id']='lightgbm';cfg['ml_schema_version']=1
        cfg['ml_parameters']=parameters('lightgbm',{k:v for k,v in native.items() if k in names})
        cfg['ml_segments']=copy.deepcopy(cfg['task']['dataset']['kwargs']['segments'])
        cfg['ml_evaluation']={'stage':'development','holdout':None}
        compose(cfg)
    from ml_governance import validate_workflow
    validate_workflow(cfg)
    if kind in ('stress','rolling') and cfg.get('ml_evaluation',{}).get('stage')=='final_holdout':
        raise ValueError('最终留出验收不允许批量成本或滚动调试，请使用开发阶段')
    if kind=='check':
        qlib.init(**cfg['qlib_init']);cal=D.calendar(freq='day');pool=cfg['task']['dataset']['kwargs']['handler']['kwargs']['instruments'];stocks=pool if isinstance(pool,list) else D.list_instruments(D.instruments(pool),as_list=True)
        assert stocks,'股票池为空'
        seg=cfg['task']['dataset']['kwargs']['segments']['test'];frame=D.features(stocks[:5],['$close','$volume'],start_time=seg[0],end_time=seg[1]);assert frame['$close'].notna().any(),'样本没有有效行情'
        save(d,{'version':qlib.__version__,'calendar_start':cal[0],'calendar_end':cal[-1],'stocks':len(stocks),'sample_rows':len(frame),'sample_missing':int(frame.isna().sum().sum()),'scope':'抽样5只股票，不代表全库质量审计','sample':json.loads(frame.head(15).reset_index().to_json(orient='records',date_format='iso'))});return
    plans=[('base',cfg)]
    if kind=='stress':
        plans=[]
        for multiplier in [1,2,3]:
            c=copy.deepcopy(cfg);cost=c['port_analysis_config']['backtest']['exchange_kwargs']
            for k in ['open_cost','close_cost','min_cost']:cost[k]*=multiplier
            plans.append((f'cost_x{multiplier}',c))
    if kind=='rolling':
        from job_config import validate
        plans=[]
        assert 1<=int(v.get('windows',3))<=5,'窗口数量须为1到5'
        for offset in range(int(v.get('windows',3))):
            assert offset<5,'最多5个窗口'
            c=copy.deepcopy(cfg);seg=c['task']['dataset']['kwargs']['segments']
            def shift(s):
                dt=datetime.date.fromisoformat(s)
                try:return dt.replace(year=dt.year+offset).isoformat()
                except ValueError:return dt.replace(year=dt.year+offset,day=28).isoformat()
            for k,dates in seg.items():seg[k]=list(map(shift,dates))
            if c.get('ml_model_id'):
                from ml_registry import compose
                c['ml_segments']={k:list(map(shift,dates)) for k,dates in cfg['ml_segments'].items()};compose(c);seg=c['task']['dataset']['kwargs']['segments']
            h=c['task']['dataset']['kwargs']['handler']['kwargs'];h.update(start_time=seg['train'][0],end_time=seg['test'][1],fit_start_time=seg['train'][0],fit_end_time=seg['train'][1]);c['port_analysis_config']['backtest'].update(start_time=seg['test'][0],end_time=seg['test'][1]);validate(c);plans.append((f'year_shift_{offset}',c))
    results=[]
    for label,c in plans:
        path=d/(label+'.yaml');path.write_text(yaml.safe_dump(c,allow_unicode=True,sort_keys=False),encoding='utf-8');print('开始实验',label,flush=True)
        from ml_runner import run_workflow
        result=run_workflow(c,d,label,ROOT/'mlruns');results.append({**result,'config':str(path)})
    save(d,{'completed':results,'note':'结果已保存至mlruns，可在实验结果页面对比；此流程不连接券商。'})
if __name__=='__main__':
    with managed_worker(Path(sys.argv[2])):
        run(sys.argv[1],Path(sys.argv[2]))

