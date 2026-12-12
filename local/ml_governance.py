"""Leakage admission and irreversible local evaluation exposure records.

This records local experiment exposure, not a claim that historical market
information was never seen outside the workbench or a publication-time PIT certificate.
"""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import ast
import hashlib
import json

from filelock import FileLock
import yaml
from storage import atomic_json, read_object

ROOT=Path(__file__).resolve().parent
LEDGER=ROOT/'data/ml_governance/exposures.json'
LABEL='Ref($close,-2)/Ref($close,-1)-1'
INFER=[{'class':'RobustZScoreNorm','kwargs':{'fields_group':'feature','clip_outlier':True}},
       {'class':'Fillna','kwargs':{'fields_group':'feature'}}]
LEARN=[{'class':'DropnaLabel'},{'class':'CSZScoreNorm','kwargs':{'fields_group':'label'}}]


def now():return datetime.now(timezone.utc).isoformat(timespec='seconds')


def calendar_for(config):
    provider=Path(config['qlib_init']['provider_uri'])
    provider=(provider if provider.is_absolute() else ROOT/provider).resolve()
    return (provider/'calendars/day.txt').read_text(encoding='utf-8').splitlines()


def normalize_evaluation(config):
    value=config.get('ml_evaluation') or {'stage':'development','holdout':None}
    if not isinstance(value,dict) or set(value)-{'stage','holdout'}:
        raise ValueError('验收设置仅接受stage及holdout')
    stage=value.get('stage','development');holdout=value.get('holdout')
    if stage not in ('development','final_holdout'):raise ValueError('未知实验阶段')
    if holdout is not None:
        if not isinstance(holdout,(list,tuple)) or len(holdout)!=2:raise ValueError('最终留出期须有开始和结束日期')
        from datetime import date
        try:a,b=[date.fromisoformat(str(x)).isoformat() for x in holdout]
        except (ValueError,TypeError):raise ValueError('最终留出期日期无效') from None
        if a>=b:raise ValueError('最终留出期开始须早于结束')
        calendar=calendar_for(config)
        if a<calendar[0] or b>calendar[-3]:raise ValueError('最终留出期超出日历或没有预留2个标签交易日')
        from bisect import bisect_left,bisect_right
        development=config.get('ml_segments',config['task']['dataset']['kwargs']['segments'])
        if bisect_left(calendar,a)<=bisect_right(calendar,development['test'][1])-1+2:
            raise ValueError('最终留出期须晚于开发测试期，并隔离2个交易日收益标签')
        holdout=[a,b]
    if stage=='final_holdout' and holdout is None:raise ValueError('独立验收须明确选择最终留出期；不会自动宣称某段历史未使用')
    config['ml_evaluation']={'stage':stage,'holdout':holdout}
    return config['ml_evaluation']


def validate_feature_contract(config,check_expressions=False, *, deep_verify=False):
    from ml_registry import MODELS,validate_model_config
    validate_model_config(config)
    from data_access import init_kwargs
    expected_init=init_kwargs(config['qlib_init']['provider_uri'], deep_verify=deep_verify)
    if config['qlib_init']!=expected_init:raise ValueError('禁止替换受控行情/表达式提供器或初始化选项')
    if expected_init.get('feature_provider') not in (None,{'class':'DailyFeatureProvider','module_path':'daily_source'}):
        raise ValueError('机器学习仅准入原生日线或受控DailyFeatureProvider行情')
    dataset=config['task']['dataset'];handler=dataset['kwargs']['handler'];h=handler['kwargs'];seg=dataset['kwargs']['segments']
    if dataset.get('class')!='DatasetH' or dataset.get('module_path')!='qlib.data.dataset':raise ValueError('禁止替换受控样本加载器')
    if set(dataset['kwargs'])!={'handler','segments'}:raise ValueError('样本配置含有未经准入的加载选项')
    if handler.get('module_path')!='qlib.contrib.data.handler':raise ValueError('禁止替换受控Alpha特征入口')
    allowed={'instruments','start_time','end_time','fit_start_time','fit_end_time','infer_processors','learn_processors','label'}
    if set(h)-allowed:raise ValueError('特征处理器含有未经时点准入的字段或加载选项：'+','.join(sorted(set(h)-allowed)))
    if h.get('label')!=[LABEL] or h.get('infer_processors')!=INFER or h.get('learn_processors')!=LEARN:
        raise ValueError('特征、标签或归一化流程偏离已验证的价量时点合同')
    if h.get('fit_start_time')!=seg['train'][0] or h.get('fit_end_time')!=seg['train'][1]:raise ValueError('归一化仅可在实际训练区间拟合')
    if h.get('start_time')!=seg['train'][0] or h.get('end_time')!=seg['test'][1]:raise ValueError('行情读取边界与样本区间不一致')
    dates=calendar_for(config)
    from bisect import bisect_left,bisect_right
    for current,following in [('train','valid'),('valid','test')]:
        if bisect_right(dates,seg[current][1])-1+2>=bisect_left(dates,seg[following][0]):
            raise ValueError('收益标签跨越'+current+'到'+following+'的边界')
    expected=config['market']
    if ',' in expected:expected=[x.strip().upper() for x in expected.split(',')]
    if h.get('instruments')!=expected:raise ValueError('处理器股票池与实验声明不一致')
    if check_expressions:
        from qlib.contrib.data.loader import Alpha158DL,Alpha360DL
        from qlib.data.data import ExpressionD
        from ml_registry import feature_set
        loader=Alpha158DL if feature_set(config)=='Alpha158' else Alpha360DL
        fields,_=loader.get_feature_config()
        future=[field for field in fields if ExpressionD.get_expression_instance(field).get_extended_window_size()[1]>0]
        if future:raise ValueError('特征表达式引用未来行情：'+str(future[:3]))
    return {'feature_contract':'ohlcv_alpha_only','training_only_normalization':True,'label_horizon':2,
            'static_snapshot_fields_admitted':False,'expression_future_windows_checked':bool(check_expressions)}


def validate_workflow(config):
    normalize_evaluation(config);contract=validate_feature_contract(config, deep_verify=True)
    from data_access import validate_reference_segments,source_status
    from data_safety import research_contract
    segments=deepcopy(config.get('ml_segments',config['task']['dataset']['kwargs']['segments']))
    if config['ml_evaluation']['holdout']:segments['final_holdout']=config['ml_evaluation']['holdout']
    validate_reference_segments(config['qlib_init']['provider_uri'],segments,config['market'],config['benchmark'])
    source=source_status(config['qlib_init']['provider_uri'])
    source_contract=research_contract(config['qlib_init']['provider_uri'])
    return {**contract,'source_contract':source_contract,'source_vintage_verified':bool(source.get('source_vintage_verified',False)),
        'status':'research_not_certified' if not source.get('source_vintage_verified') or config['ml_model_id']=='hist' else 'source_vintage_verified',
        'qualification':'Effective-date and local file hashes do not certify historical publication/revision vintages.'}


def evaluation_config(config):
    """Final evaluation uses frozen train/valid and holdout as test, never for fitting."""
    result=deepcopy(config);evaluation=normalize_evaluation(result)
    if evaluation['stage']=='final_holdout':
        segments=result['task']['dataset']['kwargs']['segments'];segments['test']=deepcopy(evaluation['holdout'])
        h=result['task']['dataset']['kwargs']['handler']['kwargs'];h['end_time']=segments['test'][1]
        result['data_handler_config']=h
        result['port_analysis_config']['backtest'].update(start_time=segments['test'][0],end_time=segments['test'][1])
        result['task']['record'][-1]['kwargs']['config']=result['port_analysis_config']
    return result


def _range(value):
    if not isinstance(value,(list,tuple)) or len(value)!=2:return None
    from datetime import date
    try:a,b=[date.fromisoformat(str(x)[:10]).isoformat() for x in value]
    except (ValueError,TypeError):return None
    return [a,b] if a<=b else None


def _historic_exposures(root,directory):
    """Only safe metadata is read; never unpickle external model objects."""
    root=Path(root);directory=Path(directory).resolve();found=[]
    def append(period,source,segment):
        parsed=_range(period)
        if parsed is None:raise ValueError('历史实验日期损坏，不能确认验收期：'+str(source))
        found.append({'range':parsed,'source':str(source),'segment':segment})
    for job in (root/'jobs').glob('*/job.json'):
        if job.parent.resolve()==directory:continue
        meta=read_object(job)
        if meta.get('kind') not in ('backtest','rolling','stress'):continue
        for file in job.parent.glob('*.yaml'):
            cfg=yaml.safe_load(file.read_text(encoding='utf-8'))
            if not isinstance(cfg,dict):raise ValueError('历史实验快照损坏，无法确认验收期独立性：'+str(file))
            segments=cfg.get('ml_segments',cfg.get('task',{}).get('dataset',{}).get('kwargs',{}).get('segments',{}))
            for key,value in segments.items():append(value,file,key)
            if cfg.get('ml_evaluation',{}).get('stage')=='final_holdout':append(cfg['ml_evaluation'].get('holdout'),file,'final_holdout')
    info_paths=list((root/'mlruns').glob('*/*/artifacts/workbench/model_info_*.json'))+list((root/'audits').glob('*/*/model_info_*.json'))
    for file in info_paths:
        if file.parent.resolve()==directory:continue
        info=read_object(file)
        for key,value in info.get('segments',{}).items():append(value,file,key)
    stores=[root/'mlruns',root/'tests_minute_source/mlruns']
    for store in stores:
        for folder in store.glob('*/*/params'):
            for key in ('train','valid','test'):
                file=folder/('dataset.kwargs.segments.'+key)
                if file.exists():
                    text=file.read_text(encoding='utf-8')
                    try:value=ast.literal_eval(text)
                    except (ValueError,SyntaxError):raise ValueError('旧实验日期无法解析，不能认证验收期：'+str(file)) from None
                    append(value,file,key)
    return found


def known_exposures(directory, root=ROOT):
    return _historic_exposures(root, directory)


def claim_evaluation(config,directory,label='base',ledger=None,history_root=None):
    """Consume before data loading; model/vendor/parameter changes cannot reset exposure."""
    evaluation=normalize_evaluation(config);ledger=Path(ledger or LEDGER);ledger.parent.mkdir(parents=True,exist_ok=True)
    root=Path(history_root or ROOT);directory=Path(directory).resolve()
    actual=evaluation_config(config)['task']['dataset']['kwargs']['segments']
    with FileLock(str(ledger)+'.lock',timeout=20):
        record=read_object(ledger) if ledger.exists() else {'schema_version':1,'events':[]}
        if record.get('schema_version')!=1 or not isinstance(record.get('events'),list):raise ValueError('验收曝光账本损坏，禁止重置后认证')
        history=_historic_exposures(root,directory)
        for event in record['events']:
            for key,period in event.get('exposed_segments',{}).items():history.append({'range':period,'source':event['id'],'segment':key,'label_expanded':True})
        # Future label observations also reveal market outcomes in the next two sessions.
        dates=calendar_for(config)
        from bisect import bisect_right
        expanded={}
        for key,period in actual.items():
            end=bisect_right(dates,period[1])-1+2
            expanded[key]=[period[0],dates[min(end,len(dates)-1)]]
        expanded_history=[]
        for historic in history:
            historic=deepcopy(historic);a,b=historic['range']
            if historic.get('label_expanded'):pass
            elif dates[0]<=b<=dates[-3]:b=dates[bisect_right(dates,b)-1+2]
            else:
                from datetime import date,timedelta
                b=(date.fromisoformat(b)+timedelta(days=14)).isoformat()
            historic['range']=[a,b];expanded_history.append(historic)
        final=actual['test'];overlaps=[h for h in expanded_history if h['range'][0]<=final[1] and final[0]<=h['range'][1]]
        if evaluation['stage']=='final_holdout' and overlaps:
            raise ValueError('最终留出期与已经训练、验证或评价过的本地历史重叠；请作为开发复查运行，不能再次标为独立验收。涉及记录：'+str(overlaps[0]['source']))
        canonical=json.dumps(config,ensure_ascii=False,sort_keys=True,default=str)
        digest=hashlib.sha256(canonical.encode()).hexdigest()
        protocol={'provider':str(Path(config['qlib_init']['provider_uri']).resolve()),'market':config['market'],
                  'holdout':evaluation.get('holdout'),'model_id':config['ml_model_id'],'model_parameters':config['ml_parameters'],
                  'development_segments':config['ml_segments'],'actual_segments':actual,'label':LABEL,'label_horizon':2,
                  'fees_and_portfolio':config['port_analysis_config'],'frozen_config_sha256':digest}
        import uuid
        event={'id':uuid.uuid4().hex,'created_at':now(),'stage':evaluation['stage'],'directory':str(directory),'label':label,
            'protocol':protocol,'exposed_segments':expanded,'status':'consumed_before_training',
            'first_local_final_evaluation':evaluation['stage']=='final_holdout',
            'independent_validation_scope':'first_local_protocol_only' if evaluation['stage']=='final_holdout' else 'development_not_independent',
            'prior_usage_status':'no_local_overlap_found_external_usage_unverified' if not overlaps else 'known_local_overlap',
            'prior_overlap_records':len(overlaps)}
        record['events'].append(event);atomic_json(ledger,record)
    return event
