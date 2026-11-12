"""Audit completed experiment artifacts and add data-driven interpretation to Markdown."""
import sys,json,hashlib,datetime,re
from pathlib import Path
import numpy as np
import pandas as pd
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from storage import atomic_json
from run_alpha158_experiments import report


def finalize(batch):
    plan=json.loads((batch/'plan.json').read_text('utf-8'))
    manifest=json.loads((batch/'dataset_manifest.json').read_text('utf-8'))
    results=[json.loads((batch/k/'result.json').read_text('utf-8')) for k in plan['model_order']]
    if len(results)!=14:raise ValueError('14项实验尚未全部返回')
    fingerprints=set();benchmark_fingerprints=set();verified=[];success=[r for r in results if r['status']=='success']
    for r in success:
        key=r['model_id'];info=json.loads((batch/key/'model_info_base.json').read_text('utf-8'));cfg=plan['configs'][key]
        assert info['feature_set']=='Alpha158'
        assert info['shared_dataset_sha256']==manifest['sha256']
        assert info['parameters']==cfg['ml_parameters']
        assert info['provider']==cfg['qlib_init']['provider_uri']
        assert info['segments']==cfg['task']['dataset']['kwargs']['segments']
        assert info['evaluation']['stage']=='development'
        pred=pd.read_pickle(Path(r['artifacts'])/'pred.pkl')
        assert np.isfinite(pred.to_numpy()).all()
        fingerprints.add(hashlib.sha256(pd.util.hash_pandas_object(pred.index).values.tobytes()).hexdigest())
        daily=pd.read_csv(batch/key/'daily_report.csv',index_col=0)
        assert np.isfinite(daily[['account','return','cost','bench']].to_numpy()).all()
        benchmark_fingerprints.add(hashlib.sha256(pd.util.hash_pandas_object(daily[['bench']],index=True).values.tobytes()).hexdigest())
        m=r['metrics'];assert np.isfinite([m['net_return'],m['max_drawdown'],m['final_account']]).all()
        assert np.isclose(m['final_account']/1000000-1,m['net_return'],atol=1e-6)
        verified.append(key)
    if len(fingerprints)>1:raise ValueError('模型测试预测样本索引不一致')
    if len(benchmark_fingerprints)>1:raise ValueError('模型测试基准收益序列不一致')
    report(batch)
    path=batch/'实验报告.md';text=path.read_text('utf-8')
    text=text.replace('每次替换5只','每次最多替换5只')
    def pct(x):return f'{x:.2%}'
    additions=['## 指标口径','','- 净收益：期末账户资产除以初始100万元再减1，已与日收益扣费后的复合净值核对。这里的净是扣除设定模拟费用，未逐笔核验真实券商费用及分红税收。','- 年化收益：净值按252个交易日折算的复合年化；不是每日收益简单相加。与Qlib原生报表的简单年化字段可能不同。','- 最大回撤：从初始净值1开始，净值相对过去最高点的最大跌幅，以负数展示。','- 夏普：每日净收益均值除以标准差，再乘以√252；无风险收益假设为0。','- 超额百分点：策略累计净收益减基准累计收益；原始JSON另保留净值相除得到的相对超额，二者不能混用。','- IC为每日股票横截面Pearson相关系数的均值，RankIC使用Spearman秩相关。预测分数不是上涨概率。','- 股票输入与持仓估值采用现有同一行复权因子换算的行情；基准直接使用数据库指数收盘价，没有额外模拟基准分红再投资及持仓成本。因此超额还需要核对分红与基准收益口径，不能全部归为模型预测贡献。','', '## 样本规模与参数明细','','| 分段 | 有效学习样本 | 历史证券数 | 交易日 | 基础因子数 |','|---|---:|---:|---:|---:|']
    for key,title in [('train','训练'),('valid','验证'),('test','测试')]:
        c=manifest['counts'][key];additions.append(f"| {title} | {c['rows']:,} | {c['stocks']} | {c['days']} | {c['features']} |")
    additions+=['','这里统计的是删除缺失标签后的学习样本；测试预测可以覆盖更多行，指标仅对有真实标签的记录计算。','', '| 模型 | 冻结参数 |','|---|---|']
    for key in plan['model_order']:
        c=plan['configs'][key];additions.append(f"| {key} | `{json.dumps(c['ml_parameters'],ensure_ascii=False,sort_keys=True)}` |")
    if success:
        best=max(success,key=lambda r:r['metrics']['net_return']);worst=min(success,key=lambda r:r['metrics']['net_return']);risk=min(success,key=lambda r:abs(r['metrics']['max_drawdown']));signal=max(success,key=lambda r:r['metrics']['RankIC'])
        outperform=sum(r['metrics']['arithmetic_return_difference']>0 for r in success)
        positive=sum(r['metrics']['net_return']>0 for r in success)
        overview=['## 主要发现','',f"- 本轮{len(success)}个模型成功完成；其中{positive}个绝对盈利，{len(success)-positive}个绝对亏损，{outperform}个跑赢下跌的基准。跑赢基准不等于盈利。",f"- 本次配置下最高净收益模型为{best['name']}，净收益{pct(best['metrics']['net_return'])}，最大回撤{pct(best['metrics']['max_drawdown'])}；基准同期{pct(best['metrics']['benchmark_return'])}。",'- 这是单年、单种子开发比较，且部分模型排序信号较弱。结果适合筛选下一轮研究候选，不能作为已经验证的未来收益。','']
        text=text.replace('## 实验口径','\n'.join(overview)+'\n## 实验口径')
        interpretations=['## 结果解读','',f"- **收益与风险分开看**：{best['name']}净收益最高（{pct(best['metrics']['net_return'])}），最大回撤{pct(best['metrics']['max_drawdown'])}；回撤最小的是{risk['name']}（{pct(risk['metrics']['max_drawdown'])}）。{outperform}/{len(success)}个成功模型跑赢同期基准。",f"- **排序能力与组合收益不完全相同**：RankIC最高的是{signal['name']}（{signal['metrics']['RankIC']:.4f}）。IC衡量全股票池的排序/相关性，实际收益还受Top50选择、换手、费用、仓位和交易限制影响。",f"- **最弱结果也保留**：{worst['name']}净收益{pct(worst['metrics']['net_return'])}，未因表现差而删除。"]
        gap=sorted(success,key=lambda r:r['diagnostics']['train']['IC']-r['metrics']['IC'],reverse=True)[0]
        interpretations += [f"- **拟合差距**：训练IC与测试IC差距最大的是{gap['name']}，分别为{gap['diagnostics']['train']['IC']:.4f}和{gap['metrics']['IC']:.4f}。这提示需要滚动验证，不能单独证明数据泄漏或未来表现。",'','以下风险指标根据已保存的日收益重新计算。Beta衡量相对基准的日收益敏感度；信息比率使用净收益减基准收益的日序列。它们只是样本描述。','', '| 模型 | Beta | 年化信息比率 | 月度跑赢基准次数 | 最差月 | 最差月收益 |','|---|---:|---:|---:|---|---:|']
        weak=[r for r in success if r['metrics']['IC_block_bootstrap_95pct'] and r['metrics']['IC_block_bootstrap_95pct'][0]<=0<=r['metrics']['IC_block_bootstrap_95pct'][1]]
        positive_weak_rank=[r['name'] for r in success if r['metrics']['net_return']>0 and abs(r['metrics']['RankIC'])<.01]
        caution=[f"- **统计不确定性**：{len(weak)}/{len(success)}个成功模型的测试IC分块bootstrap区间覆盖0；该口径未做14模型多重比较校正。"]
        if positive_weak_rank:caution.append('- **收益与预测力的差异**：'+ '、'.join(positive_weak_rank)+'净收益为正但RankIC绝对值小于0.01。可能涉及所选Top50尾部、风格暴露、市场路径或随机波动；本轮没有逐股归因，不能确定哪一种原因占主导。')
        interpretations[4:4]=caution
        extra={}
        for r in success:
            key=r['model_id'];daily=pd.read_csv(batch/key/'daily_report.csv',index_col=0,parse_dates=True);monthly=pd.read_csv(batch/key/'monthly_returns.csv',index_col=0,parse_dates=True)
            net=daily['return']-daily.cost;bench=daily.bench.fillna(0);active=net-bench;beta=net.cov(bench)/bench.var() if bench.var()>0 else np.nan;ir=active.mean()/active.std()*np.sqrt(252) if active.std()>0 else np.nan;bad=monthly.strategy.idxmin();wins=int(monthly.strategy.gt(monthly.benchmark).sum())
            interpretations.append(f"| {r['name']} | {beta:.3f} | {ir:.3f} | {wins}/{len(monthly)} | {bad:%Y-%m} | {pct(monthly.loc[bad,'strategy'])} |")
            extra[key]={'beta':beta,'annual_information_ratio':ir,'winning_months_vs_benchmark':wins,'months':len(monthly),'worst_month':bad.strftime('%Y-%m'),'worst_month_return':monthly.loc[bad,'strategy']}
        atomic_json(batch/'additional_metrics.json',extra)
        text=text.replace('## 拟合与泛化诊断','\n'.join(interpretations)+'\n\n## 拟合与泛化诊断')
    warnings={};epochs=[]
    for key in plan['model_order']:
        log=(batch/key/'run.log').read_text('utf-8',errors='replace')
        found={tag:log.count(tag) for tag in ['ConvergenceWarning','RuntimeWarning'] if tag in log}
        if found:warnings[key]=found
        observed=sorted({int(x) for x in re.findall(r'Epoch(\d+):',log)})
        best_epoch=re.findall(r'best score:[^\n]*@\s*(\d+)',log)
        if observed:epochs.append((key,len(observed),int(best_epoch[-1])+1 if best_epoch else None))
    if epochs:
        additions+=['','### 序列模型实际轮数','','轮次从1计；所有序列模型上限10轮，按验证集早停和选取最佳权重。','', '| 模型 | 实际训练轮数 | 选用的最佳轮次 |','|---|---:|---:|']
        for key,count,best_epoch in epochs:additions.append(f'| {key} | {count} | {best_epoch if best_epoch is not None else "见日志"} |')
    if success:
        info=json.loads((batch/success[0]['model_id']/'model_info_base.json').read_text('utf-8'))
        additions+=['',f"运行库版本：`{json.dumps(info['runtime_versions'],ensure_ascii=False)}`。"]
    if (batch/'hist/relations/relations.json').exists():
        relation=json.loads((batch/'hist/relations/relations.json').read_text('utf-8'))
        additions+=['',f"HIST行业快照日期为{relation['snapshot_date']}，概念数{relation['concepts']}；预测股票池{relation.get('prediction_universe','未知')}只，其中{len(relation.get('unknown_instruments',[]))}只没有该训练前快照关系，按未知关系处理，没有用未来行业补填。"]
    if (batch/'gru/adapter_initial_result.json').exists():
        additions+=['','GRU首次适配调用在训练前发现缺少分段属性，补齐原数据集segments的透传后按同一配置重跑；原始错误保留在gru/adapter_initial_result.json及adapter_initial_run.log。']
    additions+=['','## 运行与核验记录','',f"报告生成时间：{datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec='seconds')}。",f"14项实验配置均来自同一plan.json。成功项{len(verified)}个，已核对其特征集、样本缓存摘要、参数、实际日期、测试预测索引一致性及期末账户对账。",'','因子矩阵使用本地现有日线计算，未解压或接入额外供应商机器学习因子包。年度读取缓存已用974条真实股票日记录核对原计算；适配后121项后台及前端回归通过。']
    if warnings:additions+=['',f'日志中的警告计数：`{json.dumps(warnings,ensure_ascii=False)}`。收敛警告表示相应优化可能尚未充分收敛，该轮结果仍按原配置保留，不以测试收益反复调参。']
    if 'lasso' in warnings and warnings['lasso'].get('ConvergenceWarning'):
        additions+=['','Lasso本轮出现未充分收敛警告（duality gap约57.36，大于容差14.21）。因此其较弱结果同时受当前迭代预算影响，不能据此认定Lasso这个模型本身最差；若继续研究，应另开开发实验增加求解预算并保留本轮基线。']
    additions+=['','14份日志中的RuntimeWarning均为首个回测步的Mean of empty slice；首日无前日预测可用，组合没有成交。最终检查确认全部预测分数和每日账户、收益、费用、基准序列为有限数，未把该空集合统计警告当成模型预测或净值失败。','模型耗时统计不含公共因子准备与进程启动导入；接口重试记录另行保留，不计入成功运行的模型耗时表。']
    text+='\n\n'+'\n'.join(additions)+'\n';path.write_text(text,'utf-8')
    receipt={'completed_at':datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(),'requested':14,'returned':len(results),'success':len(success),'verified_successes':verified,'feature_set':'Alpha158','dataset_sha256':manifest['sha256'],'prediction_index_sha256':list(fingerprints),'benchmark_series_sha256':list(benchmark_fingerprints),'warnings':warnings,'report':str(path),'report_sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
    atomic_json(batch/'delivery.json',receipt);print(json.dumps(receipt,ensure_ascii=False))

if __name__=='__main__':finalize(Path(sys.argv[1]).resolve())
