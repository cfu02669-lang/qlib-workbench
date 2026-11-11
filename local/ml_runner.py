"""Train, predict and backtest every registered model with the same recorder contract."""
from pathlib import Path
from copy import deepcopy
import os
import hashlib
from importlib.metadata import version
os.environ.setdefault('MLFLOW_ALLOW_FILE_STORE','true')
import qlib
from qlib.utils import init_instance_by_config, flatten_dict
from qlib.workflow import R
from qlib.workflow.record_temp import SignalRecord,SigAnaRecord,PortAnaRecord
from ml_registry import MODELS
from storage import atomic_json


def run_workflow(config,directory,label='base',uri=None):
    cfg=deepcopy(config);directory=Path(directory)
    from ml_governance import validate_workflow,claim_evaluation,evaluation_config,validate_feature_contract
    admission=validate_workflow(cfg)
    evaluation=claim_evaluation(cfg,directory,label)
    cfg=evaluation_config(cfg)
    qlib.init(**cfg['qlib_init'])
    admission.update(validate_feature_contract(cfg,check_expressions=True))
    key=cfg['ml_model_id'];model_config=cfg['task']['model']
    if key=='hist':
        from ml_relations import prepare_relations
        files=prepare_relations(cfg,directory/'relations')
        model_config['kwargs']['relation_files']=files
    dataset=init_instance_by_config(cfg['task']['dataset'])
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
        recorder.set_tags(model_id=key,model_name=MODELS[key]['name'],feature_set=MODELS[key]['feature'],evaluation_stage=evaluation['stage'],research_status=admission['status'])
        R.log_params(**flatten_dict({'model_id':key,'parameters':cfg['ml_parameters']}))
        info={'model_id':key,'model_name':MODELS[key]['name'],'feature_set':MODELS[key]['feature'],
              'segments':cfg['task']['dataset']['kwargs']['segments'],'requested_segments':cfg['ml_segments'],
              'provider':cfg['qlib_init']['provider_uri'],'parameters':cfg['ml_parameters'],
              'evaluation':evaluation,'research_admission':admission,'execution_policy':execution_policy}
        from data_access import source_status
        source=source_status(cfg['qlib_init']['provider_uri'])
        info['data_catalog_id']=source.get('catalog_id');info['data_quality_version']=source.get('quality_version')
        info['runtime_versions']={name:version(name) for name in ('pyqlib','lightgbm','xgboost','catboost','torch')}
        code_root=Path(__file__).resolve().parent
        info['code_sha256']={name:hashlib.sha256((code_root/name).read_bytes()).hexdigest()
            for name in ('ml_registry.py','ml_estimator.py','ml_runner.py','ml_dnn.py','ml_pytorch_gats.py','ml_pytorch_hist.py','ml_catboost_model.py','ml_governance.py','safe_execution.py','ml_relations.py','daily_source.py','data_safety.py')}
        if key=='hist':info['relation_snapshot']=files['manifest']
        path=directory/('model_info_'+label+'.json');atomic_json(path,info)
        recorder.log_artifact(str(path),'workbench')
        print('训练模型',MODELS[key]['name'],'特征',MODELS[key]['feature'],flush=True)
        model.fit(dataset)
        R.save_objects(**{'params.pkl':model,'task':cfg['task']})
        SignalRecord(model,dataset,recorder).generate()
        SigAnaRecord(recorder=recorder,ana_long_short=False,ann_scaler=252).generate()
        PortAnaRecord(recorder=recorder,config=cfg['port_analysis_config']).generate()
        dataset.config(dump_all=False,recursive=True)
        R.save_objects(dataset=dataset)
        return {'model_id':key,'recorder_id':recorder.info['id'],'label':label,
                'evaluation_stage':evaluation['stage'],'research_status':admission['status']}
