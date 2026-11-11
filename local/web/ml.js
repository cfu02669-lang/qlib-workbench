/* Model branches share execution services, never parameter drafts. */
let mlSelected='lightgbm';
const mlDrafts={};
function mlInitial(id){
 const c=state.ml_configs[id],b=c.port_analysis_config.backtest,s=c.port_analysis_config.strategy.kwargs;
 const dates=c.ml_segments||c.task.dataset.kwargs.segments;
 return {model_id:id,provider_uri:c.qlib_init.provider_uri,market:c.market,benchmark:c.benchmark,
  topk:s.topk,n_drop:s.n_drop,account:b.account,...b.exchange_kwargs,...structuredClone(dates),
  ml_evaluation:structuredClone(c.ml_evaluation||{stage:'development',holdout:null}),model_params:structuredClone(c.ml_parameters),hist_relation:structuredClone(c.hist_relation||{source:'bigquant',path:''})};
}
function mlValues(){
 const v=Object.fromEntries(new FormData($('#configform'))),params={};
 for(const f of state.ml_models.find(m=>m.id===mlSelected).fields){params[f.key]=v['param_'+f.key];delete v['param_'+f.key]}
 for(const k of ['train','valid','test']){v[k]=[v[k+'_start'],v[k+'_end']];delete v[k+'_start'];delete v[k+'_end']}
 v.model_id=mlSelected;v.model_params=params;
 v.ml_evaluation={stage:v.evaluation_stage,holdout:v.holdout_start||v.holdout_end?[v.holdout_start,v.holdout_end]:null};
 delete v.evaluation_stage;delete v.holdout_start;delete v.holdout_end;
 if(mlSelected==='hist'){v.hist_relation={source:v.relation_source,path:v.relation_path};delete v.relation_source;delete v.relation_path}
 return v;
}
function mlCapture(){if(tab==='config'&&$('#configform'))mlDrafts[mlSelected]=mlValues()}
function mlSelectModel(id){if(!state.ml_models.some(m=>m.id===id))return;mlCapture();mlSelected=id;tab='config';render()}
function mlNav(){
 return `<div class="ml-subnav">${state.ml_models.map(m=>`<button data-ml-model="${m.id}" class="${mlSelected===m.id?'active':''}" title="${esc(m.group)}">${esc(m.name)}${m.available?'':' · 待安装'}</button>`).join('')}</div>`;
}
function mlNavBind(){document.querySelectorAll('[data-ml-model]').forEach(b=>b.onclick=()=>mlSelectModel(b.dataset.mlModel))}
function renderMLConfig(){
 if(!state.ml_models?.length){$('#page').innerHTML='<div class="banner">机器学习配置尚未加载，请刷新状态。</div>';return}
 const m=state.ml_models.find(m=>m.id===mlSelected)||state.ml_models[0];mlSelected=m.id;
 const d=mlDrafts[m.id]||mlInitial(m.id);
 const input=(key,label,value,type='text')=>field(key,label,value,type);
 const evaluation=d.ml_evaluation||{stage:'development',holdout:null};
 const bigquant=(state.databases||[]).some(db=>db.id==='bigquant'&&db.provider===d.provider_uri);
 const params=m.fields.map(f=>input('param_'+f.key,f.label,d.model_params[f.key],'number')).join('');
 $('#page').innerHTML=`<div class="ml-config" data-model="${m.id}"><div class="banner"><b>${esc(m.name)}</b> · ${esc(m.group)} · ${esc(m.feature)} · CPU训练<br>配置、草稿及训练结果按模型区分。训练/验证边界自动隔离未来收益标签，实际区间保存在任务快照中。${m.description?'<br>'+esc(m.description):''}</div>
 ${state.data_safety?`<div class="banner">BigQuant数据准入：${state.data_safety.ready?'已固定来源与复权口径；已隔离 '+esc(state.data_safety.quarantine_count)+' 条导出复权差异':'尚未就绪：'+esc(state.data_safety.error||'请检查来源')}。历史发布、更正版本未认证，当前结果属于研究用途。</div>`:''}
 <div class="ml-model-tabs">${state.ml_models.map(x=>`<button data-ml-model="${x.id}" class="${x.id===m.id?'active':'secondary'}">${esc(x.name)}</button>`).join('')}</div>
 <form id="configform"><input type="hidden" name="model_id" value="${m.id}"><div class="two"><section class="card"><h2>数据与样本</h2><div class="fields">
 <div class="wide"><label for="ml-provider">数据来源</label><select id="ml-provider" name="provider_uri">${[{name:'原机器学习日线入口',provider:state.config.qlib_init.provider_uri},...(state.databases||[])].map(x=>`<option value="${esc(x.provider)}" ${x.provider===d.provider_uri?'selected':''}>${esc(x.name)}</option>`).join('')}</select></div>
 ${input('market','股票池（csi300 / all / 逗号分隔代码）',d.market)}${input('benchmark','收益基准',d.benchmark)}
 ${['train','valid','test'].map(k=>`<div class="wide"><label>${({train:'训练集',valid:'验证集',test:'测试集'})[k]}</label><div class="fields">${input(k+'_start','开始',d[k][0],'date')}${input(k+'_end','结束',d[k][1],'date')}</div></div>`).join('')}
 </div><h3>开发与最终验收</h3><label for="evaluation_stage">运行用途</label><select id="evaluation_stage" name="evaluation_stage"><option value="development" ${evaluation.stage==='development'?'selected':''}>开发实验：用于比较模型、调参和稳健性研究</option><option value="final_holdout" ${evaluation.stage==='final_holdout'?'selected':''}>最终留出验收：锁定配置后仅使用一次</option></select>
 <div class="fields">${input('holdout_start','最终留出开始（可选）',evaluation.holdout?.[0]||'','date')}${input('holdout_end','最终留出结束（可选）',evaluation.holdout?.[1]||'','date')}</div>
 <p>最终留出须晚于开发测试期，并隔离未来收益标签。已用于训练、调参、验收或历史实验的区间不能再算独立验收；失败的验收也计为已接触。系统只记录本地可核对的使用历史。缺少历史发布版本的数据仅标记为研究数据。</p>
 <p>特征方案：${m.feature==='Alpha360'?'Alpha360：6组价量字段 × 60个历史交易日，供时序与关系模型使用。':'Alpha158：158项价量特征。'}<br>标签：T+1收盘到T+2收盘收益；数据处理器只拟合训练集。</p>
 ${m.id==='hist'?`<h3>HIST关系输入</h3><label for="relation_source">关系来源</label><select id="relation_source" name="relation_source"><option value="bigquant" ${d.hist_relation.source==='bigquant'?'selected':''}>BigQuant历史行业快照 · 申万2014一级</option><option value="csv" ${d.hist_relation.source==='csv'?'selected':''}>本地CSV：date / instrument / concept</option></select>${input('relation_path','自定义关系CSV路径（CSV来源时必填）',d.hist_relation.path)}<p>只使用训练开始前的快照；未知股票使用明确的未知关系行。关系来源和覆盖情况随任务保存。</p>`:''}
 </section><section class="card"><h2>${esc(m.name)}训练参数</h2>${params?'<div class="fields">'+params+'</div>':'<p>普通最小二乘回归无迭代轮数参数；使用截距，不合并验证集训练。</p>'}
 <h3>组合与交易</h3><div class="fields">${input('topk','持仓数量',d.topk,'number')}${input('n_drop','每次替换数量',d.n_drop,'number')}${input('account','初始资金 / 元',d.account,'number')}${input('open_cost','买入费率',d.open_cost,'number')}${input('close_cost','卖出费率',d.close_cost,'number')}${input('min_cost','最低费用 / 元',d.min_cost,'number')}${bigquant?`<input type="hidden" name="limit_threshold" value="${esc(d.limit_threshold)}"><div class="wide"><label>个股交易限制</label><p>使用本库逐日真实上下限价，缺少规则时拒绝撮合；退市持仓缺少结算证据时停止回测。</p></div>`:input('limit_threshold','统一涨跌停阈值（其他数据源）',d.limit_threshold,'number')}
 <div><label for="ml-deal">成交价格</label><select id="ml-deal" name="deal_price">${['close','open','vwap'].map(x=>`<option ${d.deal_price===x?'selected':''}>${x}</option>`).join('')}</select></div></div>
 <p>所有模型输出股票分数，再交给TopkDropout组合策略。费用和成交价仍为研究假设；BigQuant采用个股真实限价和明确的退市处理。</p></section></div>
 <div class="toolbar"><button type="button" onclick="safe(saveConfig)">保存本模型配置</button><button type="button" class="secondary" onclick="safe(()=>start('check',values()))">检查数据与配置</button><button type="button" ${m.available?'':'disabled'} onclick="safe(()=>start('backtest',values()))">训练 ${esc(m.name)} 并回测 →</button></div></form></div>`;
 mlNavBind();
 $('#ml-provider').onchange=()=>{mlCapture();renderMLConfig()};
 $('#title').textContent='机器学习配置 · '+m.name;
}
