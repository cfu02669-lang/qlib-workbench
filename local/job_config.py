"""Workbench request validation independent of GUI and process state."""
import datetime
import re
from pathlib import Path

import yaml

from data_access import init_kwargs, validate_reference_range

ROOT = Path(__file__).resolve().parent
WORKSPACE = ROOT.parents[1]


def inside(p,base=WORKSPACE):
    p=Path(p);p=(ROOT/p).resolve() if not p.is_absolute() else p.resolve()
    if not p.is_relative_to(base.resolve()): raise ValueError('路径必须位于工作区内')
    return p
def config():return yaml.safe_load((ROOT/'workflow.yaml').read_text(encoding='utf-8'))
def validate(c):
    if c.get('ml_model_id'):
        from ml_registry import validate_model_config
        validate_model_config(c)
    elif c['task']['model']['class']!='LGBModel' or c['task']['dataset']['kwargs']['handler']['class']!='Alpha158':raise ValueError('未知机器学习配置')
    seg=c['task']['dataset']['kwargs']['segments']; pairs=[]
    for k in ['train','valid','test']:
        a,b=map(datetime.date.fromisoformat,seg[k]);assert a<b,'日期起止顺序错误';pairs.append((a,b))
    assert pairs[0][1]<pairs[1][0] and pairs[1][1]<pairs[2][0],'训练、验证、测试不得重叠'
    p=inside(c['qlib_init']['provider_uri']); assert not (p/'IMPORTING').exists(),'数据集导入尚未完成'; assert (p/'calendars/day.txt').exists(),'请选择含day.txt的日线数据集；分钟数据不能运行此日线模板'
    s=c['port_analysis_config']['strategy']['kwargs'];b=c['port_analysis_config']['backtest'];m=c['task']['model']['kwargs']
    assert 1<=int(s['topk'])<=1000 and 0<=int(s['n_drop'])<=int(s['topk']),'持仓或换仓数量无效'
    assert 0<float(b['account'])<=1e12,'资金范围无效'
    if not c.get('ml_model_id'):assert 1<=int(m['num_boost_round'])<=2000 and 1<=int(m['num_threads'])<=16,'训练轮数或线程数超出限制'
    for k in ['open_cost','close_cost']:assert 0<=float(b['exchange_kwargs'][k])<0.2,'费率须在0到0.2之间'
    assert 0<=float(b['exchange_kwargs']['min_cost'])<=10000,'最低费用无效'
    assert 0<float(b['exchange_kwargs']['limit_threshold'])<1,'涨跌停阈值无效'
    assert b['exchange_kwargs']['deal_price'] in ['open','close','vwap'],'成交价格字段无效'
    dates=(p/'calendars/day.txt').read_text().splitlines()
    assert str(pairs[0][0])>=dates[0] and str(pairs[-1][1])<=dates[-1],'实验日期超出数据日历范围'
    # Membership and benchmark admission applies to every requested segment.
    ranges=c.get('ml_segments',seg)
    for name,dates in ranges.items():
        try:validate_reference_range(c['qlib_init']['provider_uri'],dates[1],c['market'],c['benchmark'],start=dates[0])
        except ValueError as error:raise ValueError(name+'区间：'+str(error)) from error
    holdout=c.get('ml_evaluation',{}).get('holdout')
    if holdout:
        try:validate_reference_range(c['qlib_init']['provider_uri'],holdout[1],c['market'],c['benchmark'],start=holdout[0])
        except ValueError as error:raise ValueError('最终留出区间：'+str(error)) from error
    return c

def build(v):
    if v.get('model_id'):
        from ml_registry import build_config
        return validate(build_config(config(),v))
    c=config();h=c['task']['dataset']['kwargs']['handler']['kwargs']; seg=c['task']['dataset']['kwargs']['segments'];b=c['port_analysis_config']['backtest'];s=c['port_analysis_config']['strategy']['kwargs'];m=c['task']['model']['kwargs']
    for k in ['provider_uri']: c['qlib_init'][k]=v.get(k,c['qlib_init'][k])
    for k in ['market','benchmark']:c[k]=v.get(k,c[k])
    h['instruments']=c['market'];b['benchmark']=c['benchmark']
    for k in ['train','valid','test']:seg[k]=v.get(k,seg[k])
    h.update(start_time=seg['train'][0],end_time=seg['test'][1],fit_start_time=seg['train'][0],fit_end_time=seg['train'][1])
    b.update(start_time=seg['test'][0],end_time=seg['test'][1])
    for k in ['topk','n_drop']:s[k]=int(v.get(k,s[k]))
    b['account']=float(v.get('account',b['account']))
    for k in ['open_cost','close_cost','min_cost','limit_threshold']:b['exchange_kwargs'][k]=float(v.get(k,b['exchange_kwargs'][k]))
    b['exchange_kwargs']['deal_price']=v.get('deal_price',b['exchange_kwargs']['deal_price'])
    for k in ['num_boost_round','num_threads','num_leaves','max_depth']:m[k]=int(v.get(k,m[k]))
    m['learning_rate']=float(v.get('learning_rate',m['learning_rate']))
    # Recreate aliases explicitly, including configs loaded without shared anchors.
    c['task']['record'][-1]['kwargs']['config']=c['port_analysis_config']
    c['qlib_init'].pop('feature_provider',None)
    c['qlib_init'].update(init_kwargs(c['qlib_init']['provider_uri']))
    return validate(c)

def apply_thread_budget(workflow, limit):
    model = workflow['task']['model']['kwargs']
    parameters = workflow.get('ml_parameters', {})
    for values in (model, parameters):
        for name in ('num_threads', 'nthread', 'n_jobs', 'thread_count'):
            value = values.get(name)
            if type(value) is int and (value < 0 or value > limit):
                values[name] = limit
    init = workflow['qlib_init']
    init['kernels'] = min(int(init.get('kernels', limit)), limit)


def resolve_run(rid, root=ROOT):
    if rid.startswith('local:'):
        name=rid.removeprefix('local:')
        if not re.fullmatch(r'dual_ma_[0-9]{8}_[0-9]{6}_[0-9]{6}',name):raise ValueError('无效本地回测ID')
        base=(root/'results').resolve()
        candidates=[base/name]+[base/db/name for db in ('legacy_three','bigquant','historical')]
        matches=[p for p in candidates if (p/'summary.json').is_file() and (p/'report.csv').is_file()]
        if len(matches)!=1:raise ValueError('本地回测不存在、尚未完成或ID冲突')
        return matches[0]
    if not rid.isalnum():raise ValueError('无效实验ID')
    found=list((root/'mlruns').glob('*/'+rid+'/meta.yaml'))
    if not found:raise ValueError('实验不存在')
    return found[0].parent

