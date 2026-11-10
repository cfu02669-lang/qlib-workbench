/* Model branches share execution services, never parameter drafts. */
let mlSelected='lightgbm';
const mlDrafts={};
function mlInitial(id){
 const c=state.ml_configs[id],b=c.port_analysis_config.backtest,s=c.port_analysis_config.strategy.kwargs;
 const dates=c.ml_segments||c.task.dataset.kwargs.segments;
 return {model_id:id,provider_uri:c.qlib_init.provider_uri,market:c.market,benchmark:c.benchmark,
  topk:s.topk,n_drop:s.n_drop,account:b.account,...b.exchange_kwargs,...structuredClone(dates),
  model_params:structuredClone(c.ml_parameters),hist_relation:structuredClone(c.hist_relation||{source:'bigquant',path:''})};
}
function mlValues(){
 const v=Object.fromEntries(new FormData($('#configform'))),params={};
 for(const f of state.ml_models.find(m=>m.id===mlSelected).fields){params[f.key]=v['param_'+f.key];delete v['param_'+f.key]}
 for(const k of ['train','valid','test']){v[k]=[v[k+'_start'],v[k+'_end']];delete v[k+'_start'];delete v[k+'_end']}
 v.model_id=mlSelected;v.model_params=params;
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
 const params=m.fields.map(f=>input('param_'+f.key,f.label,d.model_params[f.key],'number')).join('');
 $('#page').innerHTML=`<div class="ml-config" data-model="${m.id}"><div class="banner"><b>${esc(m.name)}</b> · ${esc(m.group)} · ${esc(m.feature)} · CPU训练<br>配置、草稿及训练结果按模型区分。训练/验证边界自动隔离未来收益标签，实际区间保存在任务快照中。${m.description?'<br>'+esc(m.description):''}</div>
 <div class="ml-model-tabs">${state.ml_models.map(x=>`<button data-ml-model="${x.id}" class="${x.id===m.id?'active':'secondary'}">${esc(x.name)}</button>`).join('')}</div>
 <form id="configform"><input type="hidden" name="model_id" value="${m.id}"><div class="two"><section class="card"><h2>数据与样本</h2><div class="fields">
 <div class="wide"><label for="ml-provider">数据来源</label><select id="ml-provider" name="provider_uri">${[{name:'原机器学习日线入口',provider:state.config.qlib_init.provider_uri},...(state.databases||[])].map(x=>`<option value="${esc(x.provider)}" ${x.provider===d.provider_uri?'selected':''}>${esc(x.name)}</option>`).join('')}</select></div>
 ${input('market','股票池（csi300 / all / 逗号分隔代码）',d.market)}${input('benchmark','收益基准',d.benchmark)}
 ${['train','valid','test'].map(k=>`<div class="wide"><label>${({train:'训练集',valid:'验证集',test:'测试集'})[k]}</label><div class="fields">${input(k+'_start','开始',d[k][0],'date')}${input(k+'_end','结束',d[k][1],'date')}</div></div>`).join('')}
 </div><p>特征方案：${m.feature==='Alpha360'?'Alpha360：6组价量字段 × 60个历史交易日，供时序与关系模型使用。':'Alpha158：158项价量特征。'}<br>标签：T+1收盘到T+2收盘收益；数据处理器只拟合训练集。</p>
 ${m.id==='hist'?`<h3>HIST关系输入</h3><label for="relation_source">关系来源</label><select id="relation_source" name="relation_source"><option value="bigquant" ${d.hist_relation.source==='bigquant'?'selected':''}>BigQuant历史行业快照 · 申万2014一级</option><option value="csv" ${d.hist_relation.source==='csv'?'selected':''}>本地CSV：date / instrument / concept</option></select>${input('relation_path','自定义关系CSV路径（CSV来源时必填）',d.hist_relation.path)}<p>只使用训练开始前的快照；未知股票使用明确的未知关系行。关系来源和覆盖情况随任务保存。</p>`:''}
 </section><section class="card"><h2>${esc(m.name)}训练参数</h2>${params?'<div class="fields">'+params+'</div>':'<p>普通最小二乘回归无迭代轮数参数；使用截距，不合并验证集训练。</p>'}
 <h3>组合与交易</h3><div class="fields">${input('topk','持仓数量',d.topk,'number')}${input('n_drop','每次替换数量',d.n_drop,'number')}${input('account','初始资金 / 元',d.account,'number')}${input('open_cost','买入费率',d.open_cost,'number')}${input('close_cost','卖出费率',d.close_cost,'number')}${input('min_cost','最低费用 / 元',d.min_cost,'number')}${input('limit_threshold','统一涨跌停阈值',d.limit_threshold,'number')}
 <div><label for="ml-deal">成交价格</label><select id="ml-deal" name="deal_price">${['close','open','vwap'].map(x=>`<option ${d.deal_price===x?'selected':''}>${x}</option>`).join('')}</select></div></div>
 <p>统一费用及涨跌停为研究假设。所有模型统一输出股票分数，再交给TopkDropout组合策略。</p></section></div>
 <div class="toolbar"><button type="button" onclick="safe(saveConfig)">保存本模型配置</button><button type="button" class="secondary" onclick="safe(()=>start('check',values()))">检查数据与配置</button><button type="button" ${m.available?'':'disabled'} onclick="safe(()=>start('backtest',values()))">训练 ${esc(m.name)} 并回测 →</button></div></form></div>`;
 mlNavBind();
 $('#title').textContent='机器学习配置 · '+m.name;
}
