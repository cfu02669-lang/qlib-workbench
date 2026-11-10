"""Bounded real-data training/prediction/backtest smoke for every model branch."""
import json,sys,os
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT),str(ROOT/'web')]
os.environ.update(GIT_CONFIG_COUNT='1',GIT_CONFIG_KEY_0='safe.directory',GIT_CONFIG_VALUE_0=str(ROOT.parent),MLFLOW_DISABLE_AGENT_HINT='1')
import yaml
from ml_registry import MODELS,build_config
from ml_runner import run_workflow
from subdatabases import database
from storage import atomic_json

AUDIT=ROOT/'audits/ml_models_20261111';AUDIT.mkdir(parents=True,exist_ok=True)
STOCKS=['SH600000','SH600036','SH600519','SH601857','SZ000001','SZ000002','SZ000333','SZ000858']


def small_config(key):
    base=yaml.safe_load((ROOT/'workflow.yaml').read_text(encoding='utf-8'))
    stocks=STOCKS
    if key=='mlp':
        spans=(Path(database('bigquant')['provider'])/'instruments/all.txt').read_text().splitlines()
        stocks=[line.split()[0] for line in spans if line.split()[1]<='2017-01-01' and line.split()[2]>='2018-07-01'][:80]
    cfg=build_config(base,{'model_id':key,'provider_uri':database('bigquant')['provider'],
        'market':','.join(stocks),'benchmark':'SH000300','train':['2018-04-02','2018-05-31'],
        'valid':['2018-06-01','2018-06-15'],'test':['2018-06-19','2018-06-29'],'topk':3,'n_drop':1})
    params=cfg['ml_parameters']
    for name,value in {'num_boost_round':5,'early_stopping_rounds':3,'n_epochs':1,'early_stop':2,
        'max_steps':4,'eval_steps':2,'early_stop_rounds':3,'hidden_size':8,'num_layers':1,
        'batch_size':16,'d_model':16,'nhead':2,'n_chans':8,'num_models':2,'epochs':5}.items():
        if name in params:params[name]=value
    from ml_registry import compose
    return compose(cfg)


def main():
    keys=sys.argv[1:] or list(MODELS)
    for key in keys:
        cfg=small_config(key);directory=AUDIT/key;directory.mkdir(exist_ok=True)
        atomic_json(directory/'configuration.json',cfg)
        try:
            result=run_workflow(cfg,directory,uri=AUDIT/'mlruns')
            import pandas as pd,numpy as np
            folders=list((AUDIT/'mlruns').glob('*/'+result['recorder_id']+'/artifacts'))
            assert len(folders)==1
            folder=folders[0];pred=pd.read_pickle(folder/'pred.pkl')
            report=pd.read_pickle(folder/'portfolio_analysis/report_normal_1day.pkl')
            assert not pred.empty and np.isfinite(pred.values).all()
            assert not report.empty and np.isfinite(report[['account','return','cost']].values).all()
            turnover=float(report['turnover'].abs().sum());assert turnover>0,'No actual trades in portfolio smoke'
            atomic_json(directory/'acceptance.json',{'model_id':key,'status':'passed','prediction_rows':len(pred),
                'days':len(report),'recorder_id':result['recorder_id'],'finite_predictions':True,'finite_report':True,'actual_turnover':turnover})
            print('PASS',key,len(pred),len(report),flush=True)
        except Exception as error:
            atomic_json(directory/'acceptance.json',{'model_id':key,'status':'failed','error':str(error)})
            raise

    results=[json.loads((AUDIT/key/'acceptance.json').read_text(encoding='utf-8')) for key in MODELS if (AUDIT/key/'acceptance.json').is_file()]
    atomic_json(AUDIT/'all_models.json',{'models':results,'count':len(results),'all_passed':len(results)==len(MODELS) and all(r['status']=='passed' for r in results)})


if __name__=='__main__':main()
