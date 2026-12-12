/* Credentials stay in input fields only until sent to the local backend. */
let bnEnvironment='demo',bnMarket='usdm',bnGeneration=0;
function bnProfile(){return {environment:bnEnvironment,market:bnMarket}}
function bnCurrent(g){return tab==='binance'&&bnGeneration===g}
function bnNumber(v){return v===null||v===undefined?'—':esc(v)}
function bnTable(rows,fields){return table(rows.map(r=>Object.fromEntries(fields.map(([k,label])=>[label,r[k]??'—']))))}
pages.binance=renderBinance;
async function renderBinance(){
 const g=++bnGeneration,p=bnProfile();
 $('#notice').innerHTML='';
 $('#page').innerHTML=`<section class="card">
 <div class="toolbar"><h2>币安连接</h2><span class="badge ${p.environment==='live'?'bad':''}">${p.environment==='live'?'实盘账户 · 只读':'模拟账户 · 只读'}</span></div>
 <p>先保存连接，再测试，最后查看行情与账户。本页支持系统生成的HMAC密钥，不会下单、转账或提币。</p>
 <div class="fields"><div><label for="bn-env">账户环境</label><select id="bn-env"><option value="demo" ${p.environment==='demo'?'selected':''}>模拟盘 · 虚拟资金</option><option value="live" ${p.environment==='live'?'selected':''}>实盘 · 真实账户</option></select></div>
 <div><label for="bn-market">交易市场</label><select id="bn-market"><option value="usdm" ${p.market==='usdm'?'selected':''}>U本位合约</option><option value="spot" ${p.market==='spot'?'selected':''}>现货</option></select></div>
 <div><label for="bn-proxy">连接方式（保存后生效）</label><select id="bn-proxy"><option value="system">跟随系统代理</option><option value="clash">Clash本机端口7897</option><option value="direct">直接连接</option></select></div></div>
 <p id="bn-endpoint">正在读取配置…</p><p id="bn-saved"></p>
 <form id="bn-form" autocomplete="off"><div class="fields">
 <div><label for="bn-key">API Key</label><input id="bn-key" type="password" autocomplete="off" placeholder="更换时填写完整Key" spellcheck="false"></div>
 <div><label for="bn-secret">API Secret</label><input id="bn-secret" type="password" autocomplete="new-password" placeholder="仅输入，不回显" spellcheck="false"></div>
 <div><label for="bn-origin">密钥实际创建位置（更换时必选）</label><select id="bn-origin"><option value="unknown">请选择实际创建环境</option><option value="demo">Demo Trading模拟盘API管理</option><option value="live">正式盘API管理</option></select></div></div>
 <p>模拟盘和实盘分别保存密钥，请使用对应环境创建的密钥；切换时清空尚未保存的输入。已保存后留空表示保留原密钥。</p>
 <div class="toolbar"><button id="bn-save" type="submit" disabled>保存连接</button><button id="bn-clear" type="button" class="secondary" disabled>移除本环境密钥</button></div></form>
 <div class="toolbar"><button id="bn-test" disabled>① 测试连接</button><button id="bn-account" class="secondary" disabled>② 查看余额与持仓</button></div>
 <div id="bn-status" role="status" aria-live="polite">等待操作</div></section>
 <section class="card"><div class="toolbar"><button type="button" onclick="go('bnbacktest')">使用公开行情做Qlib合约回测 →</button></div><h2>行情查询</h2><div class="fields"><div><label for="bn-symbol">交易对</label><input id="bn-symbol" value="BTCUSDT" spellcheck="false"></div><div><label for="bn-interval">K线周期</label><select id="bn-interval">${['1m','5m','15m','1h','4h','1d'].map(x=>`<option ${x==='1h'?'selected':''}>${x}</option>`).join('')}</select></div></div>
 <div class="toolbar"><button id="bn-market-load" disabled>查看行情 · 无需密钥</button></div><div id="bn-quotes"><p>读取所选环境的行情，末根未结束K线会单独标记。</p></div></section>
 <section class="card"><h2>账户与持仓</h2><div id="bn-account-data"><p>点击“查看余额与持仓”读取当前环境账户。</p></div></section>`;
 const swap=()=>{bnEnvironment=$('#bn-env').value;bnMarket=$('#bn-market').value;renderBinance()};
 $('#bn-env').onchange=swap;$('#bn-market').onchange=swap;
 const act=async(action,extra,display)=>{
  if(!bnCurrent(g))return;
  const controls=[...$('#page').querySelectorAll('button,input,select')];controls.forEach(x=>x.disabled=true);
  $('#bn-status').textContent='正在连接，请稍候…';
  try{
   const result=await api('/api/binance/'+action,{...p,...extra});
   if(!bnCurrent(g))return;
   display(result);$('#bn-status').textContent='完成 · '+new Date().toLocaleTimeString();
  }catch(e){if(bnCurrent(g)){$('#bn-status').textContent='未完成：'+e.message;if(action==='account')$('#bn-account-data').textContent='本次读取失败，未展示旧账户数据。';if(action==='market')$('#bn-quotes').textContent='本次查询失败，未展示旧行情。';}}
  finally{if(bnCurrent(g)){controls.forEach(x=>x.disabled=false);if(action==='save'){$('#bn-key').value='';$('#bn-secret').value='';}}}
 };
 function showConfig(c){$('#bn-endpoint').textContent='当前接口：'+c.base_url;$('#bn-saved').textContent=c.configured?'本环境已保存密钥（'+c.key_hint+'），Secret已用Windows账户加密。'+(c.key_origin==='unknown'?'旧配置未确认来源，不能用于在线模拟交易。':'已登记来源：'+(c.key_origin==='demo'?'模拟盘':'正式盘')):'本环境尚未保存密钥；可先查询行情。';$('#bn-proxy').value=c.proxy;}
 $('#bn-form').onsubmit=e=>{e.preventDefault();if(($('#bn-key').value||$('#bn-secret').value)&&$('#bn-origin').value==='unknown'){$('#bn-status').textContent='请先选择密钥实际创建位置';return;}return act('save',{api_key:$('#bn-key').value,api_secret:$('#bn-secret').value,key_origin:$('#bn-origin').value,proxy:$('#bn-proxy').value},c=>{showConfig(c);$('#bn-account-data').textContent='连接已保存，请重新测试或读取账户。'})};
 $('#bn-clear').onclick=()=>act('clear',{},c=>{showConfig(c);$('#bn-key').value='';$('#bn-secret').value='';$('#bn-account-data').textContent='已移除当前环境密钥。'});
 $('#bn-test').onclick=()=>act('test',{},r=>{$('#bn-account-data').textContent=r.message+'；公共接口耗时 '+r.public_latency_ms+'ms。'+(r.authenticated?'本连接仅执行读取。':'账户验证还需保存密钥。')});
 $('#bn-account').onclick=()=>act('account',{},r=>{
  const summary=r.market==='spot'?'<p>现货余额按币种显示，未换算为USDT总资产。</p>':'<p>以下汇总采用币安账户口径，多资产模式请核对估值单位。</p>'+bnTable([r.summary],[['totalWalletBalance','钱包余额'],['availableBalance','可用余额'],['totalUnrealizedProfit','未实现盈亏'],['totalMarginBalance','保证金余额']]);
  $('#bn-account-data').innerHTML=`<p>${p.environment==='demo'?'模拟盘':'实盘'} · ${r.can_trade===true?'账户报告可交易':r.can_trade===false?'账户报告不可交易':'交易权限未返回'}；本页面只读。</p>${summary}<h3>非零资产</h3>${bnTable(r.balances,r.market==='spot'?[['asset','币种'],['free','可用'],['locked','冻结']]:[['asset','币种'],['walletBalance','钱包余额'],['availableBalance','可用余额'],['unrealizedProfit','未实现盈亏']])}${r.market==='usdm'?'<h3>当前持仓</h3>'+bnTable(r.positions,[['symbol','合约'],['positionSide','持仓模式'],['positionAmt','数量（负数为空头）'],['entryPrice','开仓均价'],['markPrice','标记价'],['unRealizedProfit','未实现盈亏'],['liquidationPrice','预估强平价']]):''}`;
 });
 $('#bn-market-load').onclick=()=>act('market',{symbol:$('#bn-symbol').value,interval:$('#bn-interval').value},r=>{
  const ticker=bnTable([r.ticker],[['lastPrice','最新价'],['priceChangePercent','24小时涨跌 / %'],['highPrice','24小时最高'],['lowPrice','24小时最低'],['volume','成交量（基础资产）']]);
  const rows=r.bars.slice().reverse().map(b=>({...b,time:new Date(b.open_time).toISOString().replace('T',' ').slice(0,19)+' UTC',state:b.closed?'已完成':'进行中 · 不作收盘信号'}));
  $('#bn-quotes').innerHTML=`<p>${esc(r.symbol)} · ${esc(r.interval)} · ${esc(p.environment==='demo'?'模拟行情':'正式行情')}</p>${ticker}<h3>最近20根K线 · UTC时间</h3>${bnTable(rows,[['time','开始时间'],['open','开'],['high','高'],['low','低'],['close','收'],['volume','量'],['state','状态']])}`;
 });
 try{const c=await api('/api/binance/config',p);if(bnCurrent(g)){showConfig(c);$('#page').querySelectorAll('button').forEach(x=>x.disabled=false);}}
 catch(e){if(bnCurrent(g))$('#bn-status').textContent='配置读取失败：'+e.message;}
}
