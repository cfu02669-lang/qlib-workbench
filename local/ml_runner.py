"""Train, predict and backtest every registered model with the same recorder contract."""
from pathlib import Path
from copy import deepcopy
import os
import hashlib
os.environ.setdefault('MLFLOW_ALLOW_FILE_STORE','true')
import qlib
from qlib.utils import init_instance_by_config, flatten_dict
from qlib.workflow import R
from qlib.workflow.record_temp import SignalRecord,SigAnaRecord,PortAnaRecord
from ml_registry import MODELS,feature_set,sequence_length
from storage import atomic_json

def dataset_contract(value):
    """Qlib expands processor fit dates in place; compare explicit equivalents."""
    result=deepcopy(value);h=result['kwargs']['handler']['kwargs']
    for processor in h.get('infer_processors',[]):
        if processor.get('class')=='RobustZScoreNorm':
            p=processor.setdefault('kwargs',{})
            p.setdefault('fit_start_time',h['fit_start_time']);p.setdefault('fit_end_time',h['fit_end_time'])
    return result

def run_workflow(config,directory,label='base',uri=None,prepared_dataset=None):
    from experiment_tracker import ExperimentTracker
    tracker=ExperimentTracker(); parent=Path(directory).name
    with tracker.attempt('ml',config,parent=parent,candidate_ids=[label]) as attempt:
        return _run_workflow(config,directory,label,uri,prepared_dataset,tracker,attempt)

def _run_workflow(config,directory,label,uri,prepared_dataset,tracker,attempt):
    cfg=deepcopy(config);directory=Path(directory)
    import datetime
    phase={}
    def progress(stage,title,detail=''):
        state={'stage':stage,'title':title,'detail':detail,'label':label,'updated_at':datetime.datetime.now(datetime.timezone.utc).isoformat()}
        if phase.get('stage') != stage:tracker.record(attempt,'ml',stage,label=label)
        phase.update(stage=stage,title=title)
        atomic_json(directory/'progress.json',state)
        print(f'[{title}] {detail}',flush=True)
    progress('admission','检查数据与配置')
    from ml_governance import validate_workflow,claim_evaluation,evaluation_config,validate_feature_contract
    admission=validate_workflow(cfg)
    evaluation=claim_evaluation(cfg,directory,label)
    cfg=evaluation_config(cfg)
    qlib.init(**cfg['qlib_init'])
    admission.update(validate_feature_contract(cfg,check_expressions=True))
    from qlib.data import D
    h=cfg['task']['dataset']['kwargs']['handler']['kwargs'];pool=h['instruments']
    codes=pool if isinstance(pool,list) else D.list_instruments(D.instruments(pool),start_time=h['start_time'],end_time=h['end_time'],as_list=True)
    from daily_source import configure_daily_read_cache,DailyFeatureProvider
    def read_progress(stage,title,detail):
        if phase.get('stage') in ('features','data_check'):progress(stage,title,detail)
        else:progress(phase['stage'],phase['title'],detail.replace('仍在计算因子','准备撮合行情'))
    configure_daily_read_cache(cfg['qlib_init']['provider_uri'],codes,read_progress);DailyFeatureProvider.cache_size=4096
    key=cfg['ml_model_id'];model_config=cfg['task']['model']
    if key=='hist':
        from ml_relations import prepare_relations
        files=prepare_relations(cfg,directory/'relations')
        model_config['kwargs']['relation_files']=files
    if prepared_dataset is not None:
        stored=getattr(prepared_dataset,'_workbench_dataset_config',None)
        if stored is None or dataset_contract(stored)!=dataset_contract(cfg['task']['dataset']):
            raise ValueError('缓存样本与当前因子、股票池或时间配置不一致')
        dataset=prepared_dataset
    else:
        from ml_cache import load_or_build
        dataset,cache=load_or_build(cfg,lambda:init_instance_by_config(deepcopy(cfg['task']['dataset'])),progress)
        cfg['ml_shared_dataset_sha256']=cache.get('sha256')
        atomic_json(directory/('cache_'+label+'.json'),cache)
    for segment in ('train','valid','test'):
        frame=dataset.prepare(segment,col_set=['feature','label'],data_key='learn')
        if frame.empty or not frame['label'].notna().any().any():raise ValueError(segment+'没有可训练/评价的有效样本')
        if key=='mlp' and segment in ('train','valid') and frame.groupby(level='datetime').size().max()<50:
            raise ValueError('MLP训练与验证IC要求每日至少50只有效股票，请扩大股票池')
    model=init_instance_by_config(model_config)
    # Exchange defaults to every instrument. Only prediction-universe stocks can
    # be ordered by this portfolio, so avoid scanning unrelated Parquet stocks.
    test_features=dataset.prepare('test',col_set='feature',data_key='infer')
    cfg['port_analysis_config']['backtest']['exchange_kwargs']['codes']=sorted(test_features.index.get_level_values('instrument').unique())
    if key=='hist':
        import json
        index=json.loads(Path(files['index']).read_text(encoding='utf-8'))
        universe=cfg['port_analysis_config']['backtest']['exchange_kwargs']['codes']
        files['manifest']['prediction_universe']=len(universe)
        files['manifest']['unknown_instruments']=[s for s in universe if s not in index]
        atomic_json(directory/'relations/relations.json',files['manifest'])
    from safe_execution import configure_execution
    execution_policy=configure_execution(cfg['qlib_init']['provider_uri'],cfg['port_analysis_config'])
    experiment=directory.name+'_'+label
    with R.start(experiment_name=experiment,uri=Path(uri or directory.parents[1]/'mlruns').resolve().as_uri()):
        recorder=R.get_recorder()
        recorder.set_tags(model_id=key,model_name=MODELS[key]['name'],feature_set=feature_set(cfg),evaluation_stage=evaluation['stage'],research_status=admission['status'])
        R.log_params(**flatten_dict({'model_id':key,'parameters':cfg['ml_parameters']}))
        info={'model_id':key,'model_name':MODELS[key]['name'],'feature_set':feature_set(cfg),'sequence_length':sequence_length(cfg),'shared_dataset_sha256':cfg.get('ml_shared_dataset_sha256'),
              'segments':cfg['task']['dataset']['kwargs']['segments'],'requested_segments':cfg['ml_segments'],
              'provider':cfg['qlib_init']['provider_uri'],'parameters':cfg['ml_parameters'],
              'evaluation':evaluation,'research_admission':admission,'execution_policy':execution_policy,
              'compute_device':cfg.get('ml_compute_device','cpu')}
        from data_access import source_status
        source=source_status(cfg['qlib_init']['provider_uri'])
        info['data_catalog_id']=source.get('catalog_id');info['data_quality_version']=source.get('quality_version')
        from experiment_tracker import package_version
        info['runtime_versions']={name:package_version(name) for name in ('pyqlib','lightgbm','xgboost','catboost','torch')}
        code_root=Path(__file__).resolve().parent
        info['code_sha256']={name:hashlib.sha256((code_root/name).read_bytes()).hexdigest()
            for name in ('ml_registry.py','ml_estimator.py','ml_runner.py','ml_sequence.py','ml_dnn.py','ml_pytorch_gats.py','ml_pytorch_hist.py','ml_catboost_model.py','ml_governance.py','safe_execution.py','ml_relations.py','daily_source.py','data_safety.py')}
        if key=='hist':info['relation_snapshot']=files['manifest']
        path=directory/('model_info_'+label+'.json');atomic_json(path,info)
        recorder.log_artifact(str(path),'workbench')
        tracker.artifact(attempt,'ml','data_feature_model_account_contract',path)
        tracker.record(attempt,'ml','contract',data_catalog_id=info['data_catalog_id'],
                       feature_set=info['feature_set'], model_id=key, execution_policy=execution_policy,
                       account=cfg['port_analysis_config']['backtest']['account'])
        progress('training','训练模型',MODELS[key]['name']+' / '+feature_set(cfg))
        model.fit(dataset)
        progress('prediction','生成预测与评价',MODELS[key]['name'])
        if cfg.get('ml_comparison_diagnostics'):
            import pandas as pd
            from qlib.contrib.eva.alpha import calc_ic
            diagnostics={}
            for segment in ('train','valid','test'):
                scores=model.predict(dataset,segment=segment)
                labels=dataset.prepare(segment,col_set='label',data_key='infer').iloc[:,0]
                ic,ric=calc_ic(scores,labels)
                diagnostics[segment]={'rows':len(scores),'IC':float(ic.mean()),'RankIC':float(ric.mean())}
            diagnostic_path=directory/('split_diagnostics_'+label+'.json')
            atomic_json(diagnostic_path,diagnostics);recorder.log_artifact(str(diagnostic_path),'workbench')
        R.save_objects(**{'params.pkl':model,'task':cfg['task']})
        SignalRecord(model,dataset,recorder).generate()
        from research_protocol import tie_sensitivity
        predictions=recorder.load_object('pred.pkl').iloc[:,0].dropna()
        topk=cfg['port_analysis_config']['strategy']['kwargs']['topk']
        tied_days=[]; eligible=0
        for day,scores in predictions.groupby(level='datetime',sort=True):
            if len(scores)<topk:continue
            eligible+=1
            values=scores.nlargest(topk,keep='all')
            if len(values)>topk:
                tied_days.append({'date':day,**tie_sensitivity(scores.droplevel('datetime'),topk)})
        ties=directory/('tie_sensitivity_'+label+'.json')
        atomic_json(ties,{'eligible_days':eligible,'tied_cutoff_days':len(tied_days),'days':tied_days})
        recorder.log_artifact(str(ties),'workbench')
        tracker.artifact(attempt,'ml','tie_sensitivity',ties)
        SigAnaRecord(recorder=recorder,ana_long_short=False,ann_scaler=252).generate()
        progress('portfolio','执行组合回测','计算交易费用、净值和风险指标')
        PortAnaRecord(recorder=recorder,config=cfg['port_analysis_config']).generate()
        for role,name in (('model','params.pkl'),('prediction','pred.pkl'),('account','portfolio_analysis/report_normal_1day.pkl')):
            tracker.artifact(attempt,'ml',role,recorder.download_artifact(name))
        progress('saving','保存模型与结果')
        dataset.config(dump_all=False,recursive=True)
        R.save_objects(dataset=dataset)
        progress('complete','实验完成','训练、预测与组合回测已完成')
        return {'model_id':key,'recorder_id':recorder.info['id'],'label':label,
                'evaluation_stage':evaluation['stage'],'research_status':admission['status']}
