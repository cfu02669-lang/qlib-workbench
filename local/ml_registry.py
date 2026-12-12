"""Versioned model branches: native Qlib estimators and their input contracts."""
from copy import deepcopy
from importlib.util import find_spec
from pathlib import Path
import datetime
import math
from bisect import bisect_left,bisect_right

from storage import atomic_text,note_issue,clear_issue

ROOT=Path(__file__).resolve().parent
PROFILES=ROOT/'ml_profiles'


def field(key,label,default,lo=None,hi=None,options=None):
    return dict(key=key,label=label,default=default,min=lo,max=hi,options=options)


TREE=[field('num_boost_round','训练轮数',100,1,2000),field('early_stopping_rounds','早停轮数',15,1,500),
      field('learning_rate','学习率',.05,.000001,1),field('max_depth','树深',6,1,16),
      field('num_threads','CPU线程数',4,1,16),field('seed','随机种子',42,0,2147483647)]
NEURAL=[field('hidden_size','隐藏维度',64,4,512),field('num_layers','网络层数',2,1,6),
        field('dropout','Dropout',0.,0,.9),field('n_epochs','训练轮数',30,1,1000),
        field('early_stop','早停轮数',10,1,200),field('lr','学习率',.001,.000001,.1),
        field('batch_size','批量大小',64,2,8192),field('seed','随机种子',42,0,2147483647)]


def spec(name,group,module,cls,dependency,fields,feature='Alpha158',description=''):
    return dict(name=name,group=group,module=module,cls=cls,dependency=dependency,
                fields=deepcopy(fields),feature=feature,description=description)


MODELS={
 'ols':spec('线性回归 OLS','线性模型','linear','LinearModel','sklearn',[]),
 'ridge':spec('Ridge 岭回归','线性模型','linear','LinearModel','sklearn',[field('alpha','正则强度',1.,.000001,1000000)]),
 'lasso':spec('Lasso 回归','线性模型','linear','LinearModel','sklearn',[field('alpha','正则强度',.001,.000001,1000000)]),
 'lightgbm':spec('LightGBM','提升树','gbdt','LGBModel','lightgbm',TREE+[field('num_leaves','叶子数量',31,2,1024)]),
 'xgboost':spec('XGBoost','提升树','xgboost','XGBModel','xgboost',TREE),
 'catboost':spec('CatBoost','提升树','catboost_model','CatBoostModel','catboost',TREE),
 'mlp':spec('MLP / DNN','神经网络','pytorch_nn','DNNModelPytorch','torch',
    [field('hidden_size','隐藏维度',64,4,512),field('max_steps','训练步数',300,1,100000),
     field('early_stop_rounds','早停检查次数',20,1,1000),field('eval_steps','评估间隔',20,1,1000),
     field('lr','学习率',.001,.000001,.1),field('batch_size','批量大小',64,2,8192),field('seed','随机种子',42,0,2147483647)]),
 'lstm':spec('LSTM','时序模型','pytorch_lstm','LSTM','torch',NEURAL,feature='Alpha360'),
 'gru':spec('GRU','时序模型','pytorch_gru','GRU','torch',NEURAL,feature='Alpha360'),
 'tcn':spec('TCN','时序模型','pytorch_tcn','TCN','torch',
    [f for f in NEURAL if f['key']!='hidden_size']+[field('n_chans','卷积通道',64,4,256),field('kernel_size','卷积核',3,2,8)],feature='Alpha360'),
 'transformer':spec('Transformer','时序模型','pytorch_transformer','TransformerModel','torch',
    [f for f in NEURAL if f['key']!='hidden_size']+[field('d_model','表示维度',64,8,256),field('nhead','注意力头数',4,1,16)],feature='Alpha360'),
 'gats':spec('GATs','股票关系模型','pytorch_gats','GATs','torch',[f for f in NEURAL if f['key']!='batch_size'],feature='Alpha360'),
 'hist':spec('HIST','股票关系模型','pytorch_hist','HIST','torch',[f for f in NEURAL if f['key']!='batch_size'],feature='Alpha360',
    description='使用训练开始前的行业/概念快照；自动来源为BigQuant申万2014行业，或自定义CSV。快照有效日不等于发布时点PIT认证。'),
 'ensemble':spec('DEnsemble 双重集成','集成模型','double_ensemble','DEnsembleModel','lightgbm',
    [field('num_models','子模型数量',3,2,10),field('epochs','每个子模型训练轮数',30,2,1000),
     field('learning_rate','学习率',.05,.000001,1),field('num_leaves','叶子数量',31,2,1024),
     field('num_threads','CPU线程数',4,1,16),field('seed','随机种子',42,0,2147483647),field('decay','样本重加权衰减',.5,.01,1.)]),
}
MODELS['mlp']['description']='沿用Qlib MLP的每日IC评估约定：训练和验证每天至少50只有效股票。'

SEQUENCE_MODELS={'lstm','gru','tcn','transformer','gats','hist'}

def feature_set(cfg):
    key=cfg['ml_model_id'];value=cfg.get('ml_feature_set',MODELS[key]['feature'])
    if value not in ('Alpha158',MODELS[key]['feature']):raise ValueError('不支持该模型的特征集')
    return value

def sequence_length(cfg):
    if feature_set(cfg)=='Alpha158' and cfg['ml_model_id'] in SEQUENCE_MODELS:
        value=cfg.get('ml_sequence_length',10)
        if isinstance(value,bool) or not isinstance(value,int) or not 2<=value<=60:raise ValueError('Alpha158历史序列长度须为2至60个交易日')
        return value
    if 'ml_sequence_length' in cfg:raise ValueError('此配置不使用Alpha158历史序列')
    return None


def catalog():
    return [{'id':key,**value,'available':find_spec(value['dependency']) is not None}
            for key,value in MODELS.items()]


def parameters(model_id,values=None):
    if model_id not in MODELS:raise ValueError('未知机器学习模型')
    supplied=values or {};fields=MODELS[model_id]['fields']
    unknown=set(supplied)-{f['key'] for f in fields}
    if unknown:raise ValueError('该模型不支持参数：'+','.join(sorted(unknown)))
    result={}
    for f in fields:
        raw=supplied.get(f['key'],f['default'])
        if isinstance(raw,bool):raise ValueError(f['label']+'类型无效')
        value=float(raw)
        if not math.isfinite(value) or (f['min'] is not None and value<f['min']) or (f['max'] is not None and value>f['max']):raise ValueError(f['label']+'超出范围')
        if isinstance(f['default'],int):
            if int(value)!=value:raise ValueError(f['label']+'须为整数')
            value=int(value)
        result[f['key']]=value
    if model_id=='transformer' and result['d_model']%result['nhead']:raise ValueError('表示维度必须能被注意力头数整除')
    return result


def default_config(base,model_id):
    if model_id not in MODELS:raise ValueError('未知机器学习模型')
    cfg=deepcopy(base)
    cfg['ml_model_id']=model_id
    cfg['ml_parameters']=parameters(model_id)
    cfg['ml_schema_version']=1
    cfg['task']['dataset']['kwargs']['segments']={'train':['2018-01-01','2019-12-27'],
        'valid':['2020-01-03','2020-12-28'],'test':['2021-01-05','2021-12-31']}
    if model_id=='hist':
        from subdatabases import database
        cfg['qlib_init']['provider_uri']=database('bigquant')['provider']
        cfg['hist_relation']={'source':'bigquant','path':''}
    return compose(cfg)


def compose(cfg):
    model_id=cfg['ml_model_id'];entry=MODELS[model_id]
    params=parameters(model_id,cfg['ml_parameters']);cfg['ml_parameters']=params
    dataset=cfg['task']['dataset'];dataset['class']='DatasetH';dataset['module_path']='qlib.data.dataset'
    dataset['kwargs'].pop('step_len',None)
    handler=dataset['kwargs']['handler'];handler['class']=feature_set(cfg);handler['module_path']='qlib.contrib.data.handler'
    h=handler['kwargs'];seg=deepcopy(cfg.get('ml_segments',dataset['kwargs']['segments']))
    cfg['ml_segments']=deepcopy(seg)
    provider=Path(cfg['qlib_init']['provider_uri']);provider=provider if provider.is_absolute() else ROOT/provider
    provider=provider.resolve()
    if not provider.is_relative_to(ROOT.parents[1]):raise ValueError('数据目录须位于工作区')
    calendar=(provider/'calendars/day.txt').read_text().splitlines()
    pairs=[tuple(datetime.date.fromisoformat(x) for x in seg[k]) for k in ('train','valid','test')]
    if any(a>=b for a,b in pairs) or not pairs[0][1]<pairs[1][0] or not pairs[1][1]<pairs[2][0]:raise ValueError('训练、验证、测试日期须顺序排列且不重叠')
    if seg['train'][0]<calendar[0] or seg['test'][1]>calendar[-3]:raise ValueError('样本日期超出数据范围；测试结束后须留出2个交易日计算标签')
    # The label reaches T+2. Keep those answers strictly before the next segment.
    for current,following in [('train','valid'),('valid','test')]:
        end=min(bisect_right(calendar,seg[current][1])-1,bisect_left(calendar,seg[following][0])-3)
        if end<0 or calendar[end]<seg[current][0]:raise ValueError('样本区间不足以隔离未来收益标签')
        seg[current]=[seg[current][0],calendar[end]]
    dataset['kwargs']['segments']=seg
    instruments=cfg['market']
    if ',' in instruments:
        import re
        instruments=[s.strip().upper() for s in instruments.split(',')]
        if not instruments or any(not re.fullmatch('(SH|SZ|BJ)[0-9]{6}',s) for s in instruments):raise ValueError('自定义股票池代码格式无效')
    h.update(instruments=instruments,start_time=seg['train'][0],end_time=seg['test'][1],
        fit_start_time=seg['train'][0],fit_end_time=seg['train'][1])
    h['infer_processors']=[{'class':'RobustZScoreNorm','kwargs':{'fields_group':'feature','clip_outlier':True}},
                           {'class':'Fillna','kwargs':{'fields_group':'feature'}}]
    h['learn_processors']=[{'class':'DropnaLabel'},{'class':'CSZScoreNorm','kwargs':{'fields_group':'label'}}]
    h['label']=['Ref($close,-2)/Ref($close,-1)-1']
    cfg['data_handler_config']=h
    cfg['task']['model']={'class':'WorkbenchModel','module_path':'ml_estimator','kwargs':{'model_id':model_id,'params':params}}
    if 'ml_feature_set' in cfg:
        cfg['task']['model']['kwargs'].update(feature_set=feature_set(cfg),sequence_length=sequence_length(cfg))
    b=cfg['port_analysis_config']['backtest'];b.update(start_time=seg['test'][0],end_time=seg['test'][1],benchmark=cfg['benchmark'])
    cfg['task']['record'][-1]['kwargs']['config']=cfg['port_analysis_config']
    from ml_governance import normalize_evaluation
    normalize_evaluation(cfg)
    from data_access import init_kwargs
    cfg['qlib_init'].pop('feature_provider',None);cfg['qlib_init'].update(init_kwargs(cfg['qlib_init']['provider_uri'], deep_verify=False))
    return cfg


def profiles(base):
    return {key:load_profile(base,key) for key in MODELS}


def load_profile(base,model_id):
    import yaml
    if model_id not in MODELS:raise ValueError('未知机器学习模型')
    path=PROFILES/(model_id+'.yaml')
    if path.exists():
        try:
            cfg=yaml.safe_load(path.read_text(encoding='utf-8'))
            if not isinstance(cfg,dict) or cfg.get('ml_model_id')!=model_id:raise ValueError('模型配置损坏：'+model_id)
            result=compose(cfg);clear_issue(path);return result
        except (OSError,ValueError,TypeError,KeyError,yaml.YAMLError) as error:note_issue(path,error)
    return default_config(base,model_id)


def build_config(base,values):
    model_id=values.get('model_id','lightgbm');cfg=load_profile(base,model_id)
    cfg['qlib_init']['provider_uri']=values.get('provider_uri',cfg['qlib_init']['provider_uri'])
    for key in ('market','benchmark'):cfg[key]=values.get(key,cfg[key])
    cfg['ml_segments']={key:values.get(key,cfg['ml_segments'][key]) for key in ('train','valid','test')}
    cfg['ml_parameters']=parameters(model_id,values.get('model_params',cfg['ml_parameters']))
    cfg['ml_evaluation']=values.get('ml_evaluation',cfg.get('ml_evaluation',{'stage':'development','holdout':None}))
    if model_id=='hist':cfg['hist_relation']=values.get('hist_relation',cfg.get('hist_relation',{'source':'bigquant','path':''}))
    strategy=cfg['port_analysis_config']['strategy']['kwargs'];backtest=cfg['port_analysis_config']['backtest']
    for key in ('topk','n_drop'):strategy[key]=int(values.get(key,strategy[key]))
    backtest['account']=float(values.get('account',backtest['account']))
    for key in ('open_cost','close_cost','min_cost','limit_threshold'):backtest['exchange_kwargs'][key]=float(values.get(key,backtest['exchange_kwargs'][key]))
    backtest['exchange_kwargs']['deal_price']=values.get('deal_price',backtest['exchange_kwargs']['deal_price'])
    return compose(cfg)


def validate_model_config(cfg):
    model_id=cfg['ml_model_id'];parameters(model_id,cfg['ml_parameters'])
    if cfg['task']['model']['class']!='WorkbenchModel' or cfg['task']['model']['module_path']!='ml_estimator':raise ValueError('模型入口与注册表不匹配')
    if cfg['task']['model']['kwargs']['model_id']!=model_id or cfg['task']['model']['kwargs']['params']!=cfg['ml_parameters']:raise ValueError('模型参数与分支不一致')
    if cfg['task']['dataset']['kwargs']['handler']['class']!=feature_set(cfg):raise ValueError('模型与特征输入不匹配')
    seq=sequence_length(cfg)
    if 'ml_feature_set' in cfg:
        kwargs=cfg['task']['model']['kwargs']
        if kwargs.get('feature_set')!=feature_set(cfg) or kwargs.get('sequence_length')!=seq:raise ValueError('模型输入适配与特征配置不匹配')
    if find_spec(MODELS[model_id]['dependency']) is None:raise ValueError('缺少模型依赖：'+MODELS[model_id]['dependency'])
    if model_id=='hist':
        relation=cfg.get('hist_relation',{})
        if relation.get('source') not in ('bigquant','csv'):raise ValueError('HIST关系来源无效')
        if relation['source']=='csv':
            path=Path(relation.get('path','')).resolve()
            if not path.is_relative_to(ROOT.parents[1]) or not path.is_file():raise ValueError('请选择工作区内已有的关系CSV')
