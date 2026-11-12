"""Frozen, resumable 14-model development comparison; never selects by test profit."""
import os,sys,json,copy,time,hashlib,pickle,subprocess,datetime,traceback
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT));os.chdir(ROOT)
os.environ.update(MLFLOW_ALLOW_FILE_STORE='true',MLFLOW_DISABLE_AGENT_HINT='1',GIT_CONFIG_COUNT='1',GIT_CONFIG_KEY_0='safe.directory',GIT_CONFIG_VALUE_0=str(ROOT.parent),OMP_NUM_THREADS='4',MKL_NUM_THREADS='4',OPENBLAS_NUM_THREADS='4')
import yaml
from storage import atomic_json
from ml_registry import MODELS,SEQUENCE_MODELS,default_config,compose
from subdatabases import database


def config(key):
    base=yaml.safe_load((ROOT/'workflow.yaml').read_text('utf-8'))
    cfg=default_config(base,key);cfg['qlib_init']['provider_uri']=database('bigquant')['provider']
    cfg['market']='csi300';cfg['benchmark']='SH000300';cfg['ml_feature_set']='Alpha158'
    cfg['ml_evaluation']={'stage':'development','holdout':None}
    cfg['ml_comparison_diagnostics']=True
    cfg['ml_segments']={'train':['2018-01-01','2019-12-27'],'valid':['2020-01-03','2020-12-28'],'test':['2021-01-05','2021-12-31']}
    cfg['port_analysis_config']['strategy']['kwargs'].update(topk=50,n_drop=5)
    cfg['port_analysis_config']['backtest']['account']=1000000.
    cfg['port_analysis_config']['backtest']['exchange_kwargs'].update(deal_price='close',open_cost=.0005,close_cost=.0015,min_cost=5.)
    if key in SEQUENCE_MODELS:
        cfg['ml_sequence_length']=10
        params=cfg['ml_parameters']
        for name,value in {'n_epochs':10,'early_stop':4,'hidden_size':32,'num_layers':1,'batch_size':256,'n_chans':32,'d_model':32,'nhead':4}.items():
            if name in params:params[name]=value
    return compose(cfg)


def prepare(batch):
    import qlib
    from qlib.utils import init_instance_by_config
    from ml_governance import validate_workflow,validate_feature_contract,claim_evaluation
    cfg=config('ridge');validate_workflow(cfg);claim_evaluation(cfg,batch,'shared_dataset_preparation')
    from daily_source import configure_daily_read_cache,DailyFeatureProvider
    provider=Path(cfg['qlib_init']['provider_uri'])
    codes={line.split()[0] for line in (provider/'instruments/csi300.txt').read_text().splitlines()}
    configure_daily_read_cache(provider,codes);DailyFeatureProvider.cache_size=4096
    qlib.init(**cfg['qlib_init']);validate_feature_contract(cfg,check_expressions=True)
    frozen=copy.deepcopy(cfg['task']['dataset'])
    dataset=init_instance_by_config(cfg['task']['dataset']);dataset._workbench_dataset_config=frozen
    counts={}
    for segment in ('train','valid','test'):
        t=dataset.prepare(segment,col_set=['feature','label'],data_key='learn')
        counts[segment]={'rows':len(t),'stocks':t.index.get_level_values('instrument').nunique(),'days':t.index.get_level_values('datetime').nunique(),'features':t['feature'].shape[1]}
    dest=batch/'dataset.pkl'
    dataset.config(dump_all=True,recursive=True)
    with dest.open('wb') as f:pickle.dump(dataset,f,pickle.HIGHEST_PROTOCOL)
    with dest.open('rb') as f:restored=pickle.load(f)
    for segment,expected in counts.items():
        if len(restored.prepare(segment,col_set='feature',data_key='infer'))<expected['rows']:
            raise ValueError('缓存重载后样本缺失')
    atomic_json(batch/'dataset_manifest.json',{'sha256':hashlib.sha256(dest.read_bytes()).hexdigest(),'dataset_config':cfg['task']['dataset'],'counts':counts,'runtime':'locally generated trusted cache, never an external pickle'})
    print('PREPARED',counts,flush=True)


def one(batch,key):
    from ml_runner import run_workflow
    import pandas as pd,numpy as np
    folder=batch/key;folder.mkdir(exist_ok=True);started=time.monotonic();cfg=json.loads((folder/'configuration.json').read_text('utf-8'))
    try:
        manifest=json.loads((batch/'dataset_manifest.json').read_text('utf-8'));path=batch/'dataset.pkl'
        if hashlib.sha256(path.read_bytes()).hexdigest()!=manifest['sha256']:raise ValueError('实验缓存哈希不匹配')
        cfg['ml_shared_dataset_sha256']=manifest['sha256']
        with path.open('rb') as f:dataset=pickle.load(f)
        from daily_source import configure_daily_read_cache
        test=dataset.prepare('test',col_set='feature',data_key='infer')
        configure_daily_read_cache(cfg['qlib_init']['provider_uri'],test.index.get_level_values('instrument').unique())
        result=run_workflow(cfg,folder,uri=ROOT/'mlruns',prepared_dataset=dataset)
        artifacts=list((ROOT/'mlruns').glob('*/'+result['recorder_id']+'/artifacts'))
        if len(artifacts)!=1:raise ValueError('找不到唯一实验记录')
        a=artifacts[0];report=pd.read_pickle(a/'portfolio_analysis/report_normal_1day.pkl')
        pred=pd.read_pickle(a/'pred.pkl');label=pd.read_pickle(a/'label.pkl')
        if not np.isfinite(pred.to_numpy()).all():raise ValueError('预测分数非有限')
        initial=cfg['port_analysis_config']['backtest']['account'];net=report['return']-report.cost
        nav=(1+net).cumprod();bench=(1+report.bench.fillna(0)).cumprod();n=len(report)
        extended=pd.concat([pd.Series([1.]),nav.reset_index(drop=True)],ignore_index=True);dd=extended/extended.cummax()-1
        ret=float(nav.iloc[-1]-1);vol=float(net.std(ddof=1));sharpe=float(net.mean()/vol*np.sqrt(252)) if vol>0 else None
        from qlib.contrib.eva.alpha import calc_ic
        joined=pred.join(label,how='inner');ic,ric=calc_ic(joined.iloc[:,0],joined.iloc[:,1]);valid_ic=ic.dropna().to_numpy();rng=np.random.default_rng(42)
        boot=[]
        if len(valid_ic)>=20:
            blocks=int(np.ceil(len(valid_ic)/20))
            for _ in range(1000):
                starts=rng.integers(0,len(valid_ic),size=blocks);ix=(starts[:,None]+np.arange(20))%len(valid_ic);boot.append(float(valid_ic[ix.ravel()[:len(valid_ic)]].mean()))
        metrics={'net_return':ret,'annualized_compound_return':float(nav.iloc[-1]**(252/n)-1),'max_drawdown':float(dd.min()),'sharpe_zero_rf':sharpe,'benchmark_return':float(bench.iloc[-1]-1),'compound_relative_excess':float(nav.iloc[-1]/bench.iloc[-1]-1),'arithmetic_return_difference':ret-float(bench.iloc[-1]-1),'IC':float(ic.mean()),'RankIC':float(ric.mean()),'ICIR_unannualized':float(ic.mean()/ic.std()) if ic.std()>0 else None,'IC_block_bootstrap_95pct':list(np.quantile(boot,[.025,.975])) if boot else None,'days':n,'prediction_rows':len(pred),'turnover_sum':float(report.turnover.sum()),'mean_daily_turnover':float(report.turnover.mean()),'estimated_cost_yuan':float((report.cost*report.account.shift(1).fillna(initial)).sum()),'final_account':float(report.account.iloc[-1])}
        if not np.isclose(ret,report.account.iloc[-1]/initial-1,rtol=1e-6,atol=1e-6):raise ValueError('组合净收益与期末账户对账不符')
        monthly=pd.DataFrame({'strategy':(1+net).resample('ME').prod()-1,'benchmark':(1+report.bench.fillna(0)).resample('ME').prod()-1});monthly.to_csv(folder/'monthly_returns.csv',encoding='utf-8-sig')
        report.to_csv(folder/'daily_report.csv',encoding='utf-8-sig');ic.to_csv(folder/'daily_ic.csv');ric.to_csv(folder/'daily_rank_ic.csv')
        outcome={'model_id':key,'name':MODELS[key]['name'],'status':'success','elapsed_seconds':round(time.monotonic()-started,2),'metrics':metrics,'recorder_id':result['recorder_id'],'artifacts':str(a),'diagnostics':json.loads((folder/'split_diagnostics_base.json').read_text('utf-8'))}
    except BaseException as e:
        outcome={'model_id':key,'name':MODELS[key]['name'],'status':'failed','elapsed_seconds':round(time.monotonic()-started,2),'error':str(e),'traceback':traceback.format_exc()};traceback.print_exc()
    atomic_json(folder/'result.json',outcome);print('MODEL_RESULT',json.dumps(outcome,ensure_ascii=False,default=str),flush=True)
    return outcome['status']=='success'


def report(batch):
    results=[json.loads((batch/k/'result.json').read_text('utf-8')) for k in MODELS if (batch/k/'result.json').exists()]
    atomic_json(batch/'results.json',results)
    completed=[r for r in results if r['status']=='success'];ordered=sorted(completed,key=lambda r:r['metrics']['net_return'],reverse=True)
    def pct(v):return f'{v:.2%}' if v is not None else '—'
    def num(v):return f'{v:.3f}' if v is not None else '—'
    lines=['# Alpha158：14个机器学习模型实验报告','','日期：2026-11-12（北京时间）。','',f'已完成 {len(results)}/14 项，成功 {len(completed)} 项，失败 {len(results)-len(completed)} 项。本次是开发比较实验，不是独立最终留出验收。','', '## 实验口径','','- 数据：BigQuant 独立日线库；历史沪深300成分池，基准沪深300 SH000300；没有使用今天的成分去回填历史。','- 训练请求2018-01-01～2019-12-27；验证2020-01-03～2020-12-28；测试2021-01-05～2021-12-31。实际训练/验证边界自动隔离T+2标签，见各模型configuration.json。','- 统一基础因子Alpha158。线性、树、MLP与集成使用当天158维；LSTM/GRU/TCN/Transformer/GATs/HIST使用同一Alpha158的10交易日历史，输入158×10，按特征、时间排列，最旧至当日。历史窗口不读取未来，不跨股票串接；入池前缺失与窗口初始不足补0。','- RobustZScoreNorm只在训练区间拟合，缺失填0；训练标签按日横截面标准化。标签为次日到后日收盘收益：Ref($close,-2)/Ref($close,-1)-1。IC使用原始收益标签。','- 初始资金100万元，TopkDropout持仓50只，每次替换5只；收盘价模拟撮合，买入费率0.05%、卖出费率0.15%、单笔最低5元。使用个股真实限价、T+1及退市持仓终值保护。','- 本轮在查看比较结果前冻结配置：树模型最多100轮/早停15轮；序列模型最多10轮/早停4轮，32维、1层（TCN32通道，Transformer32维4头）、普通时序批量256；MLP沿用300训练步，隐藏64、批量64；DEnsemble为3个子模型、每个30轮。随机种子42（适用时），CPU4线程。没有按测试收益调参。','- 不同模型结构及输入历史长度不同，所以是统一基础因子的应用基线，不能解释为严格相同信息量或相同计算预算的算法排名。HIST另外使用训练开始前冻结的申万2014一级行业关系，来源未完成发布时点认证。','','## 测试期结果','','净收益已扣模型组合的交易费用。表格按净收益展示，排序仅为阅读便利。','', '| 模型 | 净收益 | 复合年化 | 最大回撤 | 夏普 | 超额百分点 | IC | RankIC | 耗时/分钟 |','|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for r in ordered:
        m=r['metrics'];lines.append(f"| {r['name']} | {pct(m['net_return'])} | {pct(m['annualized_compound_return'])} | {pct(m['max_drawdown'])} | {num(m['sharpe_zero_rf'])} | {m['arithmetic_return_difference']*100:.2f} | {num(m['IC'])} | {num(m['RankIC'])} | {r['elapsed_seconds']/60:.1f} |")
    if completed:
        b=completed[0]['metrics'];best=ordered[0];lines+=['',f"基准同期累计收益：**{pct(b['benchmark_return'])}**；测试期 {b['days']} 个交易日。按本次净收益最高的是 {best['name']}，净收益 {pct(best['metrics']['net_return'])}，这仅是当前样本中的结果。",'', '## 拟合与泛化诊断','','IC按日横截面计算，下面的训练、验证、测试指标均由各模型实际预测得到。训练—测试差距是过拟合风险线索，不能单凭这个差值判定存在未来数据。','', '| 模型 | 训练IC | 验证IC | 测试IC | 测试IC的95%区间 | 日均换手 | 估算总费用/元 |','|---|---:|---:|---:|---|---:|---:|']
        for r in completed:
            d=r['diagnostics'];m=r['metrics'];ci=m['IC_block_bootstrap_95pct'];ci_text=f'[{ci[0]:.3f}, {ci[1]:.3f}]' if ci else '样本不足'
            lines.append(f"| {r['name']} | {num(d['train']['IC'])} | {num(d['valid']['IC'])} | {num(m['IC'])} | {ci_text} | {pct(m['mean_daily_turnover'])} | {m['estimated_cost_yuan']:.2f} |")
        lines+=['','IC区间采用20交易日循环分块bootstrap、1000次、种子42，以保留部分时间相关性；区间不校正14模型比较造成的多重选择偏差，也不构成显著盈利证明。']
    lines+=['','## 失败与运行完整性','']
    failed=[r for r in results if r['status']!='success']
    lines.extend([f"- **{r['name']}**：{r['error']}；完整堆栈见对应result.json及run.log。" for r in failed] or ['全部已运行模型成功，未剔除亏损或表现差的结果。'])
    if list(batch.glob('*/attempt1_result.json')):
        lines+=['','运行基础设施说明：首次Qlib共用缓存没有保存数据本体，导致部分任务在训练前退出；随后配置对比发现Qlib会自动在归一化器内补充同一训练日期。修正保存设置，并严格比较补全后的等价配置、通过重载验证后，使用同一份冻结配置重跑；此前两类错误没有产生有效模型或收益。原错误保留在对应attempt1_result.json/attempt2_result.json及对应run.log，未用测试收益决定重跑或删选模型。']
    lines+=['','## 解释边界与下一步','','1. 本次只覆盖一个测试年份、一个随机种子和一套参数。不能根据赢家直接推断未来表现；应固定候选模型后做多个滚动样本和种子稳定性检查。','2. 同一测试期比较14个模型会产生选择偏差。该段历史已作为开发数据使用，不能重新命名为从未看过的最终留出期。','3. BigQuant历史发布/更正版本及到达时间不完整，本地SHA和有效日快照不等于完整PIT认证。现有限价和成分准入约束不能消除全部来源风险。','4. 成交模型尚不等于真实成交：没有额外冲击成本、盘口排队和逐笔流动性模拟。原生TopkDropout读取前一个交易日预测，在当前交易日收盘撮合；默认风险仓位比例0.95。仍需检验执行延迟和真实成交偏差，不能把日线回测收益直接视为可交易收益。','5. 10日Alpha158序列是本轮适配，不是原生Alpha360模型实验；HIST行业信息为额外输入，比较时需要单列理解。','6. 应进一步做成本翻倍、成交延后、退市与极端行情归因；这些额外实验本轮没有运行，不作已验证声明。','','## 原始结果与复现','','每个模型目录保存冻结configuration.json、完整run.log、result.json、训练/验证/测试IC诊断、daily_report.csv、monthly_returns.csv、daily_ic.csv和daily_rank_ic.csv。成功实验同时记录在Qlib本地mlruns，前端机器学习结果可按模型查看。','',f'实验目录：`{batch}`。`plan.json`为预先冻结的模型清单和参数；`dataset_manifest.json`记录共用样本规模及缓存SHA256；`results.json`为汇总原始数据。']
    (batch/'实验报告.md').write_text('\n'.join(lines)+'\n','utf-8')


def main(batch):
    from filelock import FileLock
    batch.mkdir(parents=True,exist_ok=True)
    with FileLock(str(ROOT/'jobs/.execution.lock'),timeout=0):
        if not (batch/'plan.json').exists():
            configs={k:config(k) for k in MODELS};atomic_json(batch/'plan.json',{'created_at':datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(),'model_order':list(MODELS),'configs':configs})
            for k,cfg in configs.items():
                (batch/k).mkdir(exist_ok=True);atomic_json(batch/k/'configuration.json',cfg)
        if not (batch/'dataset_manifest.json').exists():
            with (batch/'prepare.log').open('w',encoding='utf-8') as log:
                proc=subprocess.run([sys.executable,__file__,'--prepare',str(batch)],stdout=log,stderr=subprocess.STDOUT)
            if proc.returncode:raise RuntimeError('样本准备失败，详见prepare.log')
        for i,key in enumerate(MODELS):
            if (batch/key/'result.json').exists():continue
            atomic_json(batch/'progress.json',{'phase':'training','current':key,'index':i+1,'total':len(MODELS),'updated_at':datetime.datetime.now(datetime.timezone.utc).isoformat()})
            print('START_MODEL',i+1,key,flush=True)
            with (batch/key/'run.log').open('w',encoding='utf-8') as log:
                proc=subprocess.run([sys.executable,__file__,'--one',str(batch),key],stdout=log,stderr=subprocess.STDOUT)
            if not (batch/key/'result.json').exists():atomic_json(batch/key/'result.json',{'model_id':key,'name':MODELS[key]['name'],'status':'failed','elapsed_seconds':0,'error':f'process exit {proc.returncode}; see run.log'})
            report(batch);print('FINISH_MODEL',key,flush=True)
        atomic_json(batch/'progress.json',{'phase':'complete','total':len(MODELS)});report(batch)

if __name__=='__main__':
    if sys.argv[1]=='--prepare':prepare(Path(sys.argv[2]))
    elif sys.argv[1]=='--one':sys.exit(0 if one(Path(sys.argv[2]),sys.argv[3]) else 1)
    else:main(Path(sys.argv[1]).resolve())
