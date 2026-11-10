from pathlib import Path
import sys,os,json
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT));os.chdir(ROOT)
os.environ.update(MLFLOW_ALLOW_FILE_STORE='true',MLFLOW_DISABLE_AGENT_HINT='1',GIT_CONFIG_COUNT='1',GIT_CONFIG_KEY_0='safe.directory',GIT_CONFIG_VALUE_0=str(ROOT.parent))
import qlib,numpy as np
from data_access import init_kwargs
from qlib.contrib.data.handler import Alpha158
from qlib.data.dataset import DatasetH
from qlib.contrib.model.gbdt import LGBModel
from qlib.workflow import R
provider=Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/'tests_minute_source/real_dataset'
qlib.init(**init_kwargs(provider))
handler=Alpha158(instruments=['SZ000001','SZ000002','SH600000','SH600036','SH600519'],start_time='2013-12-02',end_time='2014-03-28',fit_start_time='2013-12-02',fit_end_time='2014-01-15')
dataset=DatasetH(handler,segments={'train':('2013-12-02','2014-01-15'),'valid':('2014-01-16','2014-02-14'),'test':('2014-02-17','2014-03-28')})
train=dataset.prepare('train',col_set=['feature','label'],data_key='learn')
assert train['feature'].shape[1]==158 and len(train)>100
model=LGBModel(loss='mse',num_leaves=7,max_depth=3,num_threads=2,min_data_in_leaf=5,learning_rate=.1)
with R.start(experiment_name='minute_source_verification',uri=(ROOT/'tests_minute_source/mlruns').as_uri()):
    model.fit(dataset,num_boost_round=10,early_stopping_rounds=3,verbose_eval=False)
    pred=model.predict(dataset)
assert len(pred)>0 and np.isfinite(pred).all()
report={'provider':str(provider),'feature_count':158,'training_rows':len(train),'prediction_rows':len(pred),'finite_predictions':True}
(ROOT/'tests_minute_source/ml_verification.json').write_text(json.dumps(report,indent=2),encoding='utf-8');print(json.dumps(report))
