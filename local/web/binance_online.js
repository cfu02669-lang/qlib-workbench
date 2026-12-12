tabs.bnonline='◉  在线行情回测';
let bnOnlineDraft=null,bnOnlineGeneration=0,bnOnlineSelected=null,bnOnlineTimer=null,bnOnlineDetail=0;
pages.bnonline=renderBinanceOnline;
function bnBacktestNav(){return `<div class="ml-subnav"><button data-tab="bnbacktest" class="${tab==='bnbacktest'?'active':''}">本地行情回测</button><button data-tab="bnonline" class="${tab==='bnonline'?'active':''}">在线行情回测</button></div>`}
function bnOnlineCurrent(g){return tab==='bnonline'&&g===bnOnlineGeneration}
function bnOnlineCapture(){if(tab==='bnonline'&&$('#bnon-form')){bnOnlineDraft=Object.fromEntries(new FormData($('#bnon-form')));bnCodePersist('binance-online-code-draft',bnOnlineDraft)}}
function bnOnlinePhase(s){return ({preparing:'准备连接',running:'运行中',stopping:'正在安全停止',stopped:'已停止',attention:'需要核对'})[s]||s}
async function bnOnlineShow(id,g){
 const seq=++bnOnlineDetail,r=await api('/api/binance/online',{id});
 if(!bnOnlineCurrent(g)||seq!==bnOnlineDetail)return;
 const active=['running','starting'].includes(r.job.status),sig=r.last_signal;
 $('#bnon-detail').innerHTML=`<h2>${esc(r.settings.symbol)} · ${esc(r.settings.interval)} · ${esc(bnOnlinePhase(r.phase))}</h2>
 <p>会话 ${esc(r.id)} · 任务${esc(r.job.status)} · 最后更新 ${esc(r.updated_at||'—')}</p>
 ${r.error?'<div class="banner">'+esc(r.error)+'。请先核对币安模拟盘；恢复不会重新发送旧委托。</div>':''}
 <p>${sig?'最近完成K线：'+new Date(sig.bar_close).toISOString()+' · '+esc('target' in sig?(sig.target===null?'维持现有数量':'目标敞口 '+sig.target)+' · '+(sig.reason||''):({1:'金叉',0:'无交叉，等待',[-1]:'死叉'})[sig.cross]):'等待下一根已完成K线；启动时不回补历史成交。'}</p>
 ${sig?.metrics?'<h3>模型与网格观察值</h3>'+bnTable([sig.metrics],Object.keys(sig.metrics).map(k=>[k,k])):''}
 ${r.settings.strategy_sha256?'<p>策略快照 SHA256：'+esc(r.settings.strategy_sha256)+'</p>':''}
 <p>下面是模拟账户实际余额，可能包含入金等账户变化，不能直接当作本策略收益。</p>
 ${r.account?bnTable([r.account],[['totalWalletBalance','钱包余额'],['availableBalance','可用余额'],['totalMarginBalance','保证金余额'],['totalUnrealizedProfit','未实现盈亏']]):'<p>尚未读到账户</p>'}
 <div class="toolbar">${active?`<button id="bnon-stop" class="secondary">停止任务 · ${r.settings.stop_action==='close'?'撤单并平掉本任务仓位':'撤单并保留仓位'}</button>`:r.phase!=='stopped'?'<button id="bnon-resume">恢复对账并继续</button><button id="bnon-resume-stop" class="secondary">恢复对账并停止</button>':''}<button id="bnon-log" class="secondary">查看任务日志</button><a href="https://demo.binance.com/" target="_blank" rel="noreferrer">打开币安模拟盘</a></div>
 <h3>持仓</h3>${bnTable(r.positions||[],[['symbol','合约'],['positionAmt','数量'],['entryPrice','开仓价'],['markPrice','标记价'],['unRealizedProfit','浮动盈亏'],['liquidationPrice','强平价']])}
 <h3>订单与成交回报</h3>${bnTable(r.orders||[],[['client_id','本任务订单号'],['order_id','币安订单ID'],['side','方向'],['status','状态'],['quantity','委托数量'],['executed_qty','实际成交数量'],['avg_price','成交均价'],['error','提示']])}
 <h3>实际成交明细与手续费</h3><p>成交明细和资金费每分钟补查，刚成交的记录可能稍后出现。</p>${bnTable((r.orders||[]).flatMap(o=>o.fills||[]),[['orderId','币安订单ID'],['side','方向'],['price','价格'],['qty','数量'],['commission','手续费'],['commissionAsset','手续费币种'],['realizedPnl','已实现盈亏']])}
 <h3>本会话该合约资金费</h3>${bnTable(r.funding||[],[['time','时间戳UTC'],['income','收支'],['asset','币种'],['incomeType','类型']])}
 <details><summary>最近运行记录</summary>${bnTable((r.events||[]).slice(-40),[['time','时间UTC'],['message','说明']])}</details>`;
 $('#bnon-log').onclick=()=>{currentJob=r.job_id;go('jobs')};
 if(active)$('#bnon-stop').onclick=()=>safe(async()=>{await api('/api/cancel',{id:r.job_id});await bnOnlineShow(id,g)});
 else if(r.phase!=='stopped'){
  $('#bnon-resume').onclick=()=>safe(()=>start('binance_online',{resume_id:id}));
  $('#bnon-resume-stop').onclick=()=>safe(()=>start('binance_online',{resume_id:id,resume_stop:true}));
 }
}
async function bnOnlineRefresh(g){
 if(!bnOnlineCurrent(g))return;
 try{
  const out=await api('/api/binance/online',{});if(!bnOnlineCurrent(g))return;
  $('#bnon-ready').textContent=out.ready?'已登记模拟盘/U本位密钥，可创建在线任务。':'尚未登记来源明确的模拟盘/U本位密钥。请在“币安连接”填写Demo Trading创建的Key和Secret；不会使用正式盘或来源不明的旧密钥。';
  $('#bnon-start').disabled=!out.ready;
  $('#bnon-sessions').innerHTML=out.sessions.length?'<div class="toolbar">'+out.sessions.map(s=>`<button data-online-session="${esc(s.id)}" class="secondary">${esc(s.symbol)} · ${esc(bnOnlinePhase(s.phase))} · ${s.orders}条委托</button>`).join('')+'</div>':'尚无在线会话。';
  $('#page').querySelectorAll('[data-online-session]').forEach(b=>b.onclick=()=>safe(async()=>{bnOnlineSelected=b.dataset.onlineSession;await bnOnlineShow(bnOnlineSelected,g)}));
  if(!bnOnlineSelected&&out.sessions.length)bnOnlineSelected=out.sessions[0].id;
  if(bnOnlineSelected)await bnOnlineShow(bnOnlineSelected,g);
 }catch(e){if(bnOnlineCurrent(g))$('#bnon-sessions').textContent=e.message;}
 finally{if(bnOnlineCurrent(g))bnOnlineTimer=setTimeout(()=>bnOnlineRefresh(g),5000);}
}
async function renderBinanceOnline(){
 clearTimeout(bnOnlineTimer);const g=++bnOnlineGeneration;
 $('#notice').innerHTML='';$('#title').textContent='币安回测 · 在线行情回测';
 const v=bnOnlineDraft||bnCodeRestore('binance-online-code-draft')||{symbol:'BTCUSDT',interval:'1m',leverage:2,order_notional:200,poll_seconds:5,duration_minutes:120,max_orders:20,stop_action:'close'};
 try{await bnLoadTemplates()}catch(e){$('#page').textContent='无法读取策略模板：'+e.message;return}
 if(!bnOnlineCurrent(g))return;
 const input=(k,label,type='number')=>field(k,label,v[k],type);
 $('#page').innerHTML=`<section class="card"><div class="toolbar"><button class="secondary" onclick="go('bnbacktest')">本地行情回测</button><button disabled>在线行情回测</button></div>
 <h2>实时行情 → 自由代码策略 → 币安模拟盘订单</h2><p>本分支是随当前市场运行的模拟交易，会在币安模拟盘产生订单和资金变化，不会回放过去日期。固定使用Demo U本位接口，与本地共用自由代码策略接口。</p>
 <p id="bnon-ready">正在检查模拟密钥配置…</p><button class="secondary" onclick="go('binance')">配置模拟盘密钥</button>
 <form id="bnon-form"><div class="fields">${input('symbol','USDT永续合约','text')}<div><label for="bnon-interval">信号周期</label><select id="bnon-interval" name="interval">${['1m','5m','15m','1h'].map(x=>`<option ${x===v.interval?'selected':''}>${x}</option>`).join('')}</select></div>
 ${input('leverage','模拟杠杆 / 1至5倍')}${input('order_notional','最大持仓名义金额 / USDT')}${input('poll_seconds','行情查询间隔 / 秒')}${input('duration_minutes','运行时长 / 分钟')}
 <div><label for="max_orders">委托次数上限 / 1～100笔</label><input id="max_orders" name="max_orders" type="number" min="1" max="100" step="1" required value="${esc(v.max_orders??20)}"><p>反向平仓和开仓分别计数；达到上限后按停止设置处理仓位，最终平仓可能额外产生委托。</p></div>
 <div><label for="bnon-stop-action">正常停止时</label><select id="bnon-stop-action" name="stop_action"><option value="close" ${v.stop_action==='close'?'selected':''}>撤销本任务挂单，并平掉本任务仓位</option><option value="keep" ${v.stop_action==='keep'?'selected':''}>撤销挂单，保留仓位供手工管理</option></select></div>${bnCodePanel('bnon',v)}</div>
 <p>要求该合约初始空仓、无挂单，账户为单向、单资产模式且没有其他合约仓位。准备时设为逐仓及所选杠杆。程序只处理本任务订单；发现未知仓位、状态不明订单或断线时停止发新订单。</p>
 <p>敞口还受账户权益25%乘杠杆的预算上限限制，加仓需有足够可用保证金，不自动抬高预算满足最小订单。启动后等待新K线完成，由代码决定是否下单。运行期间占用本工作台任务通道。停止需联网完成撤单和平仓；异常状态请核对模拟盘，不会将未确认的仓位当作已平仓。</p>
 <div class="toolbar"><button id="bnon-start" type="submit" disabled>启动币安模拟盘交易 →</button></div><p id="bnon-error" role="status"></p></form></section>
 <section class="card"><h2>在线模拟会话</h2><div id="bnon-sessions">正在读取…</div></section><section class="card" id="bnon-detail"><p>选择会话查看实际订单、账户和资金费。</p></section>`;
 $('#bnon-form').oninput=bnOnlineCapture;$('#bnon-form').onchange=bnOnlineCapture;
 bnCodeBind('bnon',bnOnlineCapture);
 $('#bnon-form').onsubmit=async e=>{e.preventDefault();bnOnlineCapture();const count=Number(bnOnlineDraft.max_orders);if(!Number.isInteger(count)||count<1||count>100){$('#bnon-error').textContent='委托次数上限（max_orders）须为1～100的整数';return}$('#bnon-error').textContent='';$('#bnon-start').disabled=true;try{await start('binance_online',bnOnlineDraft)}catch(error){if(bnOnlineCurrent(g)){$('#bnon-error').textContent=error.message;$('#bnon-start').disabled=false}}};
 await bnOnlineRefresh(g);
}
