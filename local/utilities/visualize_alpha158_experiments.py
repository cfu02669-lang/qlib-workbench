"""Verified static figures for the existing Markdown experiment report."""
import sys,json,hashlib,re,datetime
from pathlib import Path
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.font_manager import FontProperties
from matplotlib.patches import FancyBboxPatch,FancyArrowPatch
from matplotlib.colors import LinearSegmentedColormap,TwoSlopeNorm
from matplotlib.ticker import PercentFormatter

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from storage import atomic_json
BLUE='#2563A6';GOLD='#C17C12';INK='#172B42';GRAY='#64748B';GRID='#E2E8F0';OLIVE='#597C58'
FONT=FontProperties(fname=r'C:\Windows\Fonts\msyh.ttc').get_name()
plt.rcParams.update({'font.family':FONT,'font.size':11,'axes.titlesize':14,'axes.labelsize':11,'axes.spines.top':False,'axes.spines.right':False,'axes.edgecolor':'#CBD5E1','axes.labelcolor':INK,'text.color':INK,'xtick.color':GRAY,'ytick.color':INK,'axes.unicode_minus':False,'figure.facecolor':'white','axes.facecolor':'white','savefig.facecolor':'white','svg.fonttype':'path'})

def cell_foreground(rgba):
    rgb=np.asarray(rgba[:3]);linear=np.where(rgb<=.04045,rgb/12.92,((rgb+.055)/1.055)**2.4)
    luminance=float(linear@np.array([.2126,.7152,.0722]))
    return '#FFFFFF' if 1.05/(luminance+.05)>=(luminance+.05)/.05 else '#000000'


def main(batch):
    out=batch/'charts';out.mkdir(exist_ok=True)
    results=json.loads((batch/'results.json').read_text('utf-8'));assert len(results)==14 and all(r['status']=='success' for r in results)
    plan=json.loads((batch/'plan.json').read_text('utf-8'));sample=json.loads((batch/'dataset_manifest.json').read_text('utf-8'))
    ranked=sorted(results,key=lambda r:r['metrics']['net_return'],reverse=True)
    ids=[r['model_id'] for r in ranked];labels={'ols':'OLS','ridge':'Ridge','lasso':'Lasso','lightgbm':'LightGBM','xgboost':'XGBoost','catboost':'CatBoost','mlp':'MLP / DNN','lstm':'LSTM','gru':'GRU','tcn':'TCN','transformer':'Transformer','gats':'GATs','hist':'HIST','ensemble':'DEnsemble'}
    frames={};nav={};drawdown={};monthly={};benchmark=None;charts=[]
    basis=pd.Timestamp('2021-01-04')
    for r in results:
        key=r['model_id'];f=pd.read_csv(batch/key/'daily_report.csv',index_col=0,parse_dates=True);assert len(f)==242
        n=(1+f['return']-f.cost).cumprod();assert np.isclose(n.iloc[-1]-1,r['metrics']['net_return'],atol=1e-8)
        assert np.isclose(f.account.iloc[-1]/1e6-1,r['metrics']['net_return'],atol=1e-8)
        curve=pd.concat([pd.Series([1.],index=[basis]),n]);dd=curve/curve.cummax()-1
        assert np.isclose(dd.min(),r['metrics']['max_drawdown'],atol=1e-8)
        if benchmark is None:benchmark=pd.concat([pd.Series([1.],index=[basis]),(1+f.bench).cumprod()])
        else:np.testing.assert_allclose((1+f.bench).cumprod(),benchmark.iloc[1:],rtol=0,atol=1e-12)
        frames[key]=f;nav[key]=curve;drawdown[key]=dd
        m=pd.read_csv(batch/key/'monthly_returns.csv',index_col=0,parse_dates=True)
        independently=(1+f['return']-f.cost).resample('ME').prod()-1
        np.testing.assert_allclose(m.strategy,independently,atol=1e-12)
        monthly[key]=(m.strategy-m.benchmark)*100
        ic=pd.read_csv(batch/key/'daily_ic.csv',index_col=0).iloc[:,0]
        assert np.isclose(ic.mean(),r['metrics']['IC'],atol=1e-12)
    metrics=pd.DataFrame([{'model':r['model_id'],'name':labels[r['model_id']],**{k:v for k,v in r['metrics'].items() if not isinstance(v,list)},'elapsed_seconds':r['elapsed_seconds'],**{seg+'_IC':r['diagnostics'][seg]['IC'] for seg in ['train','valid','test']}} for r in ranked])
    metrics.to_csv(out/'chart_metrics.csv',index=False,encoding='utf-8-sig');pd.DataFrame(nav).assign(benchmark=benchmark).to_csv(out/'nav_paths.csv',encoding='utf-8-sig');pd.DataFrame(monthly).T.to_csv(out/'monthly_excess_pp.csv',encoding='utf-8-sig')
    def title(fig,title,subtitle):
        fig.suptitle(title,x=.055,y=.98,ha='left',fontsize=19,fontweight='bold')
        fig.text(.055,.934,subtitle,ha='left',va='top',fontsize=10.5,color=GRAY)
    def save(fig,name,description,source,formula):
        fig.savefig(out/(name+'.png'),dpi=160,bbox_inches='tight',pad_inches=.2)
        charts.append({'id':name,'png':name+'.png','description':description,'source':source,'formula':formula})
        plt.close(fig)
    colors=[GOLD if k=='gru' else BLUE for k in ids]
    # Logical flow, not a duration or a certification funnel.
    fig,ax=plt.subplots(figsize=(15,9));ax.set_axis_off();ax.set_xlim(0,1);ax.set_ylim(0,1)
    title(fig,'01  从历史行情到回测结果','同一基础因子 · 历史沪深300股票池 · 14个模型 · 逻辑步骤，不表示耗时比例')
    def box(x,y,w,h,heading,body,accent=BLUE):
        ax.add_patch(FancyBboxPatch((x,y),w,h,boxstyle='round,pad=0.012,rounding_size=.012',edgecolor='#CBD5E1',facecolor='#F8FAFC',lw=1.2))
        ax.text(x+.017,y+h-.035,heading,fontsize=13,fontweight='bold',color=accent,va='top')
        ax.text(x+.017,y+h-.09,body,fontsize=11,va='top',linespacing=1.65)
    def arrow(a,b):ax.add_patch(FancyArrowPatch(a,b,arrowstyle='-|>',mutation_scale=15,color=GRAY,lw=1.4,connectionstyle='arc3'))
    box(.025,.66,.28,.20,'1  行情与历史股票池','BigQuant 日线、同日复权因子\n按当日沪深300成分取样\n哈希与已有交易规则校验')
    box(.36,.66,.28,.20,'2  Alpha158 与样本','仅计算历史价量表达式\n训练 / 验证 / 测试分开\n归一化只在训练段拟合')
    box(.695,.66,.28,.20,'3  两种模型输入','8个模型：当日158维\n6个序列模型：158 × 10日\nHIST另加训练前行业快照')
    arrow((.305,.76),(.36,.76));arrow((.64,.76),(.695,.76))
    box(.695,.31,.28,.24,'4  训练、验证、测试','训练：2018—2019\n验证：2020，早停选权重\n开发测试：2021，输出预测\n14模型共用同一基础样本')
    box(.36,.31,.28,.24,'5  Qlib 组合回测','使用前一交易日预测\nTop50 / 每次最多替换5只\n收盘撮合、费用、T+1\n真实限价与退市终值保护')
    box(.025,.31,.28,.24,'6  复核与展示','预测索引和基准一致\n净值、费用、账户对账\nIC / 回撤 / 月度表现\n保留亏损结果与重试记录')
    arrow((.835,.66),(.835,.55));arrow((.695,.43),(.64,.43));arrow((.36,.43),(.305,.43))
    ax.text(.025,.15,'关键边界',fontsize=12,fontweight='bold',color=GOLD)
    ax.text(.025,.065,'本轮是开发比较，测试期已被查看；统一基础因子不等于完全相同的信息量。\n数据仍未通过完整PIT验收，最新发现的代码映射缺口尚未修复并重跑。',fontsize=11,linespacing=1.8)
    fig.subplots_adjust(top=.89,bottom=.03,left=.03,right=.98)
    save(fig,'01_workflow','实验的真实逻辑流程',['plan.json','dataset_manifest.json','*/model_info_base.json'],'Steps reflect frozen configurations and existing execution policies; not measured durations.')
    # Date widths use actual elapsed calendar dates; counts are learning samples.
    fig,ax=plt.subplots(figsize=(14,5.5));title(fig,'02  时间切分与有效样本','请求日期区间按时间长度绘制；条数是删除缺失标签后的学习样本')
    cfg=plan['configs']['gru'];segments=cfg['ml_segments']
    for y,(seg,label,col) in enumerate([('test','开发测试',OLIVE),('valid','验证',GOLD),('train','训练',BLUE)]):
        a,b=pd.to_datetime(segments[seg]);left=mdates.date2num(a);width=mdates.date2num(b)-left+1;c=sample['counts'][seg]
        ax.barh(y,width,left=left,height=.53,color=col)
        ax.text(left+width/2,y,f"{c['days']}个交易日 · {c['stocks']}只\n{c['rows']:,}条",ha='center',va='center',color='white',fontsize=11,fontweight='bold')
        ax.text(left+width/2,y-.38,f'{a:%Y-%m-%d} → {b:%Y-%m-%d}',ha='center',fontsize=10,color=GRAY)
    ax.set_yticks([0,1,2],['开发测试','验证','训练']);ticks=pd.to_datetime(['2018-01-01','2019-01-01','2020-01-01','2021-01-01','2022-01-01']);ax.set_xticks(mdates.date2num(ticks),['2018','2019','2020','2021','2022']);ax.set_xlim(mdates.date2num(pd.Timestamp('2017-12-01')),mdates.date2num(pd.Timestamp('2022-02-01')));ax.set_ylim(-.65,2.6);ax.grid(axis='x',color=GRID);ax.set_axisbelow(True)
    fig.text(.06,.025,'标签使用T+1至T+2收盘收益；分段边界隔离未来标签。有效预测行数与学习样本条数不同。',fontsize=10,color=GRAY);fig.subplots_adjust(top=.82,left=.1,bottom=.16)
    save(fig,'02_time_split','样本分段与规模',['plan.json','dataset_manifest.json'],'Calendar-time interval widths; counts from cached learn samples.')
    # Signed returns, exact labels, explicit benchmark.
    fig,ax=plt.subplots(figsize=(13,8));title(fig,'03  14模型累计净收益','2021-01-05—2021-12-31 · 已扣设定费用 · 初始资金100万元')
    vals=np.array([r['metrics']['net_return']*100 for r in ranked]);yy=np.arange(14);ax.barh(yy,vals,color=colors,height=.63)
    for y,v in zip(yy,vals):ax.text(v+(.2 if v>=0 else -.2),y,f'{v:+.2f}%',va='center',ha='left' if v>=0 else 'right',fontsize=11,bbox=dict(facecolor='white',edgecolor='none',pad=1))
    br=ranked[0]['metrics']['benchmark_return']*100;ax.axvline(0,color=INK,lw=1);ax.axvline(br,color=GRAY,ls='--',lw=1.5,label=f'沪深300基准 {br:.2f}%');ax.set_yticks(yy,[labels[k] for k in ids]);ax.invert_yaxis();ax.set_xlim(-8,14);ax.set_xlabel('累计净收益 / %');ax.grid(axis='x',color=GRID);ax.set_axisbelow(True);ax.legend(loc='lower right',frameon=False)
    fig.text(.06,.015,'10个模型绝对盈利、4个绝对亏损；14个均跑赢下跌的基准。Lasso本轮存在收敛警告。',fontsize=10,color=GRAY);fig.subplots_adjust(top=.86,bottom=.1,left=.15,right=.95)
    save(fig,'03_net_return','绝对净收益及同期基准',['results.json','*/daily_report.csv'],'100 * (final_account / 1000000 - 1).')
    fig,ax=plt.subplots(figsize=(13,7.5));title(fig,'04  收益与回撤的组合','每个点代表一个模型；向左为回撤更小，向上为收益更高；灰线为基准累计收益')
    xs=[abs(r['metrics']['max_drawdown'])*100 for r in ranked];ys=vals;ax.scatter(xs,ys,c=colors,s=65,edgecolor='white',lw=.8,zorder=3)
    ax.axhline(0,color=INK,lw=.8);ax.axhline(br,color=GRAY,ls='--',lw=1.2);ax.set_xlim(8.8,20.5);ax.set_ylim(-8,14);ax.grid(color=GRID);ax.set_axisbelow(True);ax.set_xlabel('最大回撤幅度 / %（越小越好）');ax.set_ylabel('累计净收益 / %');ax.text(20.15,br+.2,'基准',ha='right',color=GRAY)
    offsets={'gru':(8,6),'lstm':(8,8),'gats':(8,9),'transformer':(8,8),'xgboost':(8,0),'ensemble':(-14,14),'ols':(8,-5),'tcn':(8,8),'hist':(-12,5),'lightgbm':(8,-12),'catboost':(8,0),'mlp':(8,8),'ridge':(8,-10),'lasso':(8,-4)}
    for k,x,y in zip(ids,xs,ys):
        dx,dy=offsets[k];ax.annotate(labels[k],(x,y),xytext=(dx,dy),textcoords='offset points',ha='left' if dx>=0 else 'right',fontsize=10,bbox=dict(facecolor='white',alpha=.85,edgecolor='none',pad=1))
    fig.text(.06,.02,'本图是已实现结果的描述，不是未来收益/回撤预测。',color=GRAY,fontsize=10);fig.subplots_adjust(top=.84,left=.1,right=.96,bottom=.14)
    save(fig,'04_risk_return','收益与回撤的关系',['results.json'],'x=abs(max_drawdown)*100; y=net_return*100.')
    # All 14 curves, same scale, direct facet identity.
    fig,axes=plt.subplots(5,3,figsize=(16,17),sharex=True,sharey=True);title(fig,'05  全部模型净值走势','统一纵轴 · 蓝线/金线：模型，灰色虚线：沪深300基准 · 2021-01-04仅作起始净值1的基数')
    low=min(min(v.min() for v in nav.values()),benchmark.min());high=max(max(v.max() for v in nav.values()),benchmark.max());ticks=[basis,pd.Timestamp('2021-07-01'),pd.Timestamp('2021-12-31')]
    for ax,key,r in zip(axes.flat,ids,ranked):
        ax.plot(nav[key].index,nav[key],color=GOLD if key=='gru' else BLUE,lw=1.6);ax.plot(benchmark.index,benchmark,color=GRAY,ls='--',lw=1.1);ax.axhline(1,color=GRID,lw=.8);ax.set_ylim(low-.025,high+.025);ax.grid(axis='y',color=GRID);ax.set_title(f"{labels[key]}  {r['metrics']['net_return']:+.2%}",loc='left',fontsize=12);ax.set_xticks(ticks,['01-04','07-01','12-31']);ax.tick_params(labelsize=9,labelbottom=True)
    axes.flat[-1].axis('off');axes.flat[-1].text(.02,.76,'同一时间窗、同一纵轴\n242个测试交易日\n起点净值 = 1\n净值 = 连乘(1+收益−费用)',va='top',fontsize=13,linespacing=1.8,transform=axes.flat[-1].transAxes)
    fig.subplots_adjust(top=.90,hspace=.48,wspace=.25,bottom=.045,left=.065,right=.97)
    save(fig,'05_nav_small_multiples','14模型与基准的净值轨迹',['*/daily_report.csv'],'NAV=cumprod(1+return-cost); benchmark=cumprod(1+bench); prepend basis value 1.')
    fig,ax=plt.subplots(figsize=(13,8));title(fig,'06  最大回撤对比','模型顺序与净收益图一致；负数表示从净值高点跌落的最大幅度')
    vals_dd=[r['metrics']['max_drawdown']*100 for r in ranked];ax.barh(yy,vals_dd,color=colors,height=.63)
    for y,v in zip(yy,vals_dd):ax.text(v-.23,y,f'{v:.2f}%',ha='right',va='center',fontsize=11)
    ax.set_yticks(yy,[labels[k] for k in ids]);ax.invert_yaxis();ax.set_xlim(-22,0);ax.set_xlabel('最大回撤 / %');ax.axvline(0,color=INK,lw=.9);ax.grid(axis='x',color=GRID);ax.set_axisbelow(True);fig.subplots_adjust(top=.86,bottom=.1,left=.15,right=.96)
    save(fig,'06_drawdown','全部模型的最大回撤',['*/daily_report.csv','results.json'],'Minimum of NAV / historical running max NAV - 1, including starting NAV=1.')
    matrix=pd.DataFrame(monthly).T.loc[ids].to_numpy();limit=np.ceil(np.abs(matrix).max());cmap=LinearSegmentedColormap.from_list('signed',[BLUE,'#FFFFFF',GOLD])
    fig,ax=plt.subplots(figsize=(16,8.8));title(fig,'07  月度超额收益','模型月收益减沪深300月收益 · 单位：百分点 · 颜色和数字都以0为界')
    im=ax.imshow(matrix,aspect='auto',cmap=cmap,norm=TwoSlopeNorm(vmin=-limit,vcenter=0,vmax=limit));ax.set_yticks(yy,[labels[k] for k in ids]);ax.set_xticks(range(12),[f'{i:02d}月' for i in range(1,13)]);ax.tick_params(length=0)
    for i in range(14):
        for j in range(12):ax.text(j,i,f'{matrix[i,j]:+.1f}',ha='center',va='center',fontsize=9.5,color=cell_foreground(im.cmap(im.norm(matrix[i,j]))))
    cb=fig.colorbar(im,ax=ax,fraction=.025,pad=.025);cb.set_label('月度超额 / 百分点');fig.text(.055,.02,'这里是逐月收益差，不是把各月超额相加得到全年超额。仅2021年1—12月。',fontsize=10,color=GRAY);fig.subplots_adjust(top=.86,bottom=.11,left=.14,right=.95)
    save(fig,'07_monthly_excess','超额在不同月份是否一致',['*/monthly_returns.csv','*/daily_report.csv'],'100 * (monthly model compounded net return - monthly compounded benchmark return).')
    fig,ax=plt.subplots(figsize=(12,8));title(fig,'08  训练、验证、测试IC','同一模型跨样本段的实际预测相关性；跨年差距只能提示泛化风险，不能单独证明数据泄漏')
    arr=np.array([[r['diagnostics'][seg]['IC'] for seg in ['train','valid','test']] for r in ranked]);im=ax.imshow(arr,aspect='auto',cmap=LinearSegmentedColormap.from_list('ic',['#F3F7FC',BLUE]),vmin=0,vmax=max(.2,arr.max()))
    for i in range(14):
        for j in range(3):ax.text(j,i,f'{arr[i,j]:.4f}',ha='center',va='center',color=cell_foreground(im.cmap(im.norm(arr[i,j]))),fontsize=11)
    ax.set_yticks(yy,[labels[k] for k in ids]);ax.set_xticks([0,1,2],['训练 2018—2019','验证 2020','开发测试 2021']);ax.tick_params(length=0);fig.colorbar(im,ax=ax,pad=.03,fraction=.035,label='日均IC');fig.subplots_adjust(top=.85,bottom=.09,left=.18,right=.94)
    save(fig,'08_generalization_ic','训练与样本外表现的差距',['*/split_diagnostics_base.json'],'Mean daily Pearson correlation between scores and raw T+2 labels in each segment.')
    fig,ax=plt.subplots(figsize=(14,8.5));title(fig,'09  测试IC与不确定性','点：日均IC；横线：20交易日循环分块bootstrap的95%区间（1000次，种子42）')
    for y,r in enumerate(ranked):
        m=r['metrics'];lo,hi=m['IC_block_bootstrap_95pct'];value=m['IC'];ax.errorbar(value,y,xerr=[[value-lo],[hi-value]],fmt='o',color=GOLD if r['model_id']=='gru' else BLUE,ecolor=GOLD if r['model_id']=='gru' else BLUE,capsize=4,lw=1.8,ms=6)
        ax.text(.043,y,f'{value:.4f}  [{lo:.4f}, {hi:.4f}]',va='center',fontsize=10)
    ax.axvline(0,color=GRAY,ls='--',lw=1.3);ax.set_yticks(yy,[labels[k] for k in ids]);ax.invert_yaxis();ax.set_xlim(-.014,.074);ax.set_xlabel('IC（相关系数，无量纲）');ax.grid(axis='x',color=GRID);ax.set_axisbelow(True);ax.set_xticks([-.01,0,.01,.02,.03,.04]);fig.text(.06,.02,'区间覆盖0表示该口径下证据较弱；未校正14模型比较的选择偏差，不能据此判定未来盈利。',fontsize=10,color=GRAY);fig.subplots_adjust(top=.85,left=.15,right=.98,bottom=.12)
    save(fig,'09_ic_uncertainty','测试IC估计与区间',['results.json','*/daily_ic.csv'],'Existing 20-day circular block-bootstrap confidence intervals, without multiple-comparison correction.')
    fig,axes=plt.subplots(1,2,figsize=(15,8),sharey=True);title(fig,'10  交易费用与成功任务耗时','费用按日费用率 × 前日账户资产累计；耗时不含公共因子准备、启动导入与失败重试')
    costs=[r['metrics']['estimated_cost_yuan']/10000 for r in ranked];minutes=[r['elapsed_seconds']/60 for r in ranked]
    for ax,values,unit in [(axes[0],costs,'累计模拟费用 / 万元'),(axes[1],minutes,'成功任务耗时 / 分钟')]:
        ax.barh(yy,values,color=colors,height=.63)
        for y,v in zip(yy,values):ax.text(v+.08,y,f'{v:.2f}',va='center',fontsize=10)
        ax.set_xlim(0,max(values)*1.2);ax.set_xlabel(unit);ax.grid(axis='x',color=GRID);ax.set_axisbelow(True)
    axes[0].set_yticks(yy,[labels[k] for k in ids]);axes[0].invert_yaxis();fig.subplots_adjust(top=.85,left=.13,right=.97,bottom=.1,wspace=.13)
    save(fig,'10_cost_and_runtime','成本与计算开销',['results.json','*/daily_report.csv'],'Costs=sum(cost * previous_account); runtime=successful elapsed_seconds/60.')
    seq=['lstm','gru','tcn','transformer','gats','hist'];epoch_rows=[]
    for key in seq:
        log=(batch/key/'run.log').read_text('utf-8',errors='replace');epochs={int(v) for v in re.findall(r'Epoch(\d+):',log)};best=re.findall(r'best score:[^\n]*@\s*(\d+)',log);epoch_rows.append({'model':key,'epochs':len(epochs),'best_epoch':int(best[-1])+1,'cap':10})
    atomic_json(out/'actual_epochs.json',epoch_rows)
    fig,ax=plt.subplots(figsize=(13,6));title(fig,'11  序列模型实际训练轮数','上限10轮；蓝条表示实际训练轮数，金色圆点表示验证集选用的最佳轮次（从1计）')
    ey=np.arange(6);ax.barh(ey,[r['epochs'] for r in epoch_rows],color=BLUE,height=.54,label='实际训练');ax.scatter([r['best_epoch'] for r in epoch_rows],ey,color=GOLD,s=80,zorder=3,label='最佳权重所在轮次');ax.axvline(10,color=GRAY,ls='--',label='训练上限10轮')
    for y,r in enumerate(epoch_rows):ax.text(r['epochs']+.15,y,f"训练{r['epochs']}轮 / 选第{r['best_epoch']}轮",va='center',fontsize=10,bbox=dict(facecolor='white',edgecolor='none',alpha=.95,pad=1.5))
    ax.set_yticks(ey,[labels[k] for k in seq]);ax.invert_yaxis();ax.set_xlim(0,12);ax.set_xticks(range(0,11,2));ax.set_xlabel('轮次');ax.grid(axis='x',color=GRID);ax.set_axisbelow(True);ax.legend(loc='upper left',bbox_to_anchor=(0,1.12),ncol=3,frameon=False,fontsize=10);fig.subplots_adjust(top=.76,bottom=.13,left=.15,right=.97)
    save(fig,'11_training_epochs','序列训练预算、早停与最佳权重',['*/run.log','plan.json'],'Unique logged Epoch indices count; best-score zero-based epoch plus 1.')
    # Insert one self-contained visual section, retaining all existing prose/tables.
    report=batch/'实验报告.md';original=report.read_text('utf-8');backup=batch/'实验报告_补图前.md'
    start='<!-- EXPERIMENT_VISUALS_START -->';end='<!-- EXPERIMENT_VISUALS_END -->'
    base=re.sub(re.escape(start)+r'.*?'+re.escape(end)+r'\n*','',original,flags=re.S)
    if not backup.exists():backup.write_text(base,'utf-8')
    captions=[
      ('先看流程','01_workflow','从数据到回测的完整链路。历史股票池、训练内归一化、输入适配和执行规则分别发挥不同作用；这不是完整PIT认证流程。'),
      ('样本怎样划分','02_time_split','训练约14.3万条、验证约7.2万条、测试约7.2万条。每个模型都使用同一份基础样本；序列模型另取10日历史。'),
      ('模型到底赚了多少','03_net_return','GRU本轮累计净收益11.70%，基准为−6.21%。4个模型仍然绝对亏损，即使它们跑赢了基准。'),
      ('收益对应多大风险','04_risk_return','GRU净收益最高，CatBoost最大回撤最小；收益和回撤应同时比较。不同参数预算与输入历史长度会影响可比性。'),
      ('收益是怎样走出来的','05_nav_small_multiples','逐个模型对照同一基准，采用完全相同的纵轴；没有只展示赢家。初始1是归一化基数，实际评价仍为242个测试交易日。'),
      ('最大回撤能否接受','06_drawdown','顺序沿用收益排名，便于上下对照。最大回撤为历史实现值，不是未来风险上限。'),
      ('超额集中在哪些月份','07_monthly_excess','颜色呈现月份差异，格内数字供精确查看。这里的月度超额不能直接累加为年度超额。'),
      ('样本内外差距','08_generalization_ic','XGBoost训练IC约0.1903，测试约0.0184。差距提示泛化风险，原因不能仅由这张图确定。'),
      ('预测力有多不确定','09_ic_uncertainty','8个模型的区间覆盖0。区间未作14模型多重比较校正；有正收益也不等于已证明稳定预测力。'),
      ('费用与计算代价','10_cost_and_runtime','模拟累计费用约4.5万—5.0万元，对100万元初始资金有实际影响。Transformer计算耗时最长，不能仅凭模型复杂程度判断效果。'),
      ('训练为何提前结束','11_training_epochs','实际训练与最终采用的权重轮次不同：最优权重来自验证集，测试集不参与选轮数。')]
    lines=[start,'## 图表导览','','本节为同一批14模型实验补图，统计区间和模型结果沿用原实验。每幅图可单独打开原图查看。','', '**数据使用边界：** 最新PIT检验复现了300114→302132的代码映射缺口，并指出发布版本链不足。本批实验尚未按这些发现修复并重跑，图中结果仍属于研究快照。[查看PIT检验报告](../../audits/bigquant_pit_20261112/时点一致性检验报告.md)。','','图表导航：流程与切分（01—02）；收益与风险（03—07）；泛化、不确定性和开销（08—11）。']
    for heading,name,caption in captions:
        lines+=['',f'### {name[:2]} · {heading}','',f'![{heading}](charts/{name}.png)','',caption+f' [查看高清图](charts/{name}.png)']
    lines+=['','图表依据：results.json、dataset_manifest.json、各模型daily_report.csv、monthly_returns.csv、分段IC诊断及训练日志。图表用数据、公式和来源映射保存在charts/chart_manifest.json；下方原始参数、指标表和限制说明继续保留。',end,'']
    section='\n'.join(lines)+'\n'
    if '## 实验口径' not in base:raise ValueError('未找到原报告插入位置')
    updated=base.replace('## 实验口径',section+'## 实验口径',1)
    assert updated.replace(section,'',1)==base
    source_report=report
    try:report.write_text(updated,'utf-8')
    except PermissionError:
        report=batch/'实验报告_图表版.md'
        report.write_text(updated,'utf-8')
    atomic_json(out/'chart_manifest.json',{'charts':charts,'count':len(charts),'period':['2021-01-05','2021-12-31'],'models':ids,'source_results_sha256':hashlib.sha256((batch/'results.json').read_bytes()).hexdigest(),'notes':['Static PNG figures in Markdown, not interactive charts.','Original experiment snapshot; PIT issues not repaired or rerun by this visualization task.']})
    from PIL import Image,ImageOps,ImageDraw
    thumbs=[]
    for item in charts:
        pic=Image.open(out/item['png']).convert('RGB');pic.thumbnail((750,840));tile=Image.new('RGB',(790,900),'#EDF2F7');tile.paste(pic,((790-pic.width)//2,30));ImageDraw.Draw(tile).text((20,870),item['id'],fill=INK);thumbs.append(tile)
    for page,group in enumerate([thumbs[:6],thumbs[6:]],1):
        sheet=Image.new('RGB',(1580,900*((len(group)+1)//2)),'white')
        for i,tile in enumerate(group):sheet.paste(tile,((i%2)*790,(i//2)*900))
        sheet.save(out/f'contact_{page}.png')
    receipt={'charts':len(charts),'models':14,'retrained':False,'report':str(report),'report_sha256':hashlib.sha256(report.read_bytes()).hexdigest(),'source_report':str(source_report),'original_report_updated':report==source_report,'original_report_backup':str(backup),'original_report_sha256':hashlib.sha256(backup.read_bytes()).hexdigest(),'chart_sources':str(out/'chart_manifest.json')}
    atomic_json(batch/'visual_delivery.json',receipt)
    # Keep the latest report receipt current while retaining its pre-visual version.
    delivery=batch/'delivery.json';old=json.loads(delivery.read_text('utf-8'));prior=batch/'delivery_before_visuals.json'
    if not prior.exists():atomic_json(prior,old)
    if report==source_report:
        old.update(report_sha256=receipt['report_sha256'],visual_figures=len(charts),visual_receipt='visual_delivery.json');atomic_json(delivery,old)
    print(json.dumps(receipt,ensure_ascii=False))

if __name__=='__main__':main(Path(sys.argv[1]).resolve())
