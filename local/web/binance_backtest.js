/* Historical research uses public data; account credentials never enter job payloads. */
tabs.bnbacktest='⌁  币安回测';
let bnBtDraft=null,bnBtGeneration=0,bnBtDetailGeneration=0;
pages.bnbacktest=renderBinanceBacktest;
function bnBtInitial(){
 const end=new Date();end.setUTCHours(0,0,0,0);end.setUTCHours(-1);
 const begin=new Date(end);begin.setUTCDate(begin.getUTCDate()-7);
 return {environment:'live',market:'usdm',symbol:'BTCUSDT',interval:'1h',start:begin.toISOString().slice(0,16),end:end.toISOString().slice(0,16),
 cash:10000,short_window:5,long_window:20,leverage:2,margin_fraction:0.2,fee_rate:0.0005,slippage_bps:2,maintenance_rate:0.005,liquidation_fee:0.005,direction:'both'};
}
function bnBtCapture(){if(tab==='bnbacktest'&&$('#bnbt-form')){bnBtDraft=Object.fromEntries(new FormData($('#bnbt-form')));bnCodePersist('binance-local-code-draft',bnBtDraft)}}
function bnBtChart(report,initial){
 if(!report.length)return '<p>没有净值记录</p>';
 const data=[{equity:initial},...report],values=data.map(r=>Number(r.equity));
 const low=Math.min(...values),high=Math.max(...values),width=900,height=190;
 const pts=data.filter((_,i)=>i%Math.max(1,Math.ceil(data.length/1500))===0||i===data.length-1).map(r=>{
  const i=data.indexOf(r);return `${55+i/(data.length-1)*width},${220-(Number(r.equity)-low)/(high-low||1)*height}`;
 }).join(' ');
 return `<svg viewBox="0 0 1000 250" role="img" aria-label="合约扣费净值，包含未实现盈亏与资金费"><line x1="55" x2="955" y1="220" y2="220" stroke="#3b4049"/><text x="2" y="35" fill="#9eafc4">${high.toFixed(2)}</text><text x="2" y="220" fill="#9eafc4">${low.toFixed(2)}</text><polyline fill="none" stroke="#168ae3" stroke-width="2" points="${pts}"/></svg>`;
}
async function bnBtShow(id,g){
 const detailGeneration=++bnBtDetailGeneration;
 const r=await api('/api/binance/backtests',{id});
 if(tab!=='bnbacktest'||g!==bnBtGeneration||detailGeneration!==bnBtDetailGeneration)return;
 const s=r.summary, pct=x=>(Number(x)*100).toFixed(2)+'%';
 $('#bnbt-detail').innerHTML=`<h2>${esc(s.symbol)} · ${esc(s.interval)} · ${esc(s.environment==='live'?'正式历史行情':'模拟历史行情')}</h2>
 <p>${esc(s.start)} — ${esc(s.end)} UTC · ${s.bars}根K线 · ${s.filled_orders}笔成交 · ${s.liquidated?'发生强平，之后停止开仓':'未触发强平'}</p>
 ${table([{'初始资金 / USDT':s.initial_cash,'期末权益 / USDT':s.final_equity,'净收益':pct(s.net_return),'最大回撤':pct(s.max_drawdown),'手续费':s.fees,'资金费净收支':s.funding_pnl,'未实现盈亏':s.unrealized_pnl}])}
 ${bnBtChart(r.report,s.initial_cash)}<p>净值包含手续费、资金费和未平仓浮盈亏；不把只实现的利润当作总收益。</p>
 ${s.settings.strategy_sha256?'<p>自由代码快照 SHA256：'+esc(s.settings.strategy_sha256)+'</p><a href="/api/binance-backtest-export?id='+encodeURIComponent(id)+'&name=strategy.py" download>下载本次策略快照 ↓</a>':''}
 <details><summary>引擎与本次研究假设</summary><p>${esc(s.engine)} · Qlib ${esc(s.qlib_version)}</p>${s.assumptions.map(x=>'<p>'+esc(x)+'</p>').join('')}</details>
 <div class="toolbar">${['report.csv','trades.csv','funding.csv','signals.csv','daily.csv','summary.json'].map(name=>`<a href="/api/binance-backtest-export?id=${encodeURIComponent(id)}&name=${encodeURIComponent(name)}" download="${esc(id+'_'+name)}">${esc(({ 'report.csv':'逐K线账户','trades.csv':'成交与拒单','funding.csv':'资金费记录','signals.csv':'策略信号','daily.csv':'每日结算','summary.json':'配置与来源'})[name])} ↓</a>`).join('')}</div>
 <h3>每日结算 · UTC</h3>${bnTable(r.daily,[['date','日期'],['wallet','钱包余额'],['equity','账户权益'],['daily_pnl','当日盈亏'],['position_qty','持仓数量'],['isolated_margin','逐仓保证金'],['fees','累计手续费'],['funding_pnl','累计资金费']])}
 <h3>成交与拒单（最多展示200条，完整记录可导出）</h3>${bnTable(r.trades.slice(-200),[['time','时间UTC'],['status','结果'],['side','方向'],['quantity','数量'],['price','成交价'],['fee','手续费'],['realized_pnl','已实现盈亏'],['reason','原因']])}
 <h3>实际持仓资金费（正数为收入）</h3>${bnTable(r.funding,[['datetime','时间UTC'],['rate','资金费率'],['quantity','结算持仓'],['mark_price','结算标记价'],['cash_flow','收支 / USDT']])}`;
}
async function renderBinanceBacktest(){
 const g=++bnBtGeneration,v=bnBtDraft||bnCodeRestore('binance-local-code-draft')||bnBtInitial();$('#notice').innerHTML='';$('#title').textContent='币安回测 · 本地行情回测';
 try{await bnLoadTemplates()}catch(e){$('#page').textContent='无法读取策略模板：'+e.message;return}
 if(tab!=='bnbacktest'||g!==bnBtGeneration)return;
 const input=(k,label,type='number')=>field(k,label,v[k],type);
 $('#page').innerHTML=`<section class="card"><div class="toolbar"><button disabled>本地行情回测</button><button class="secondary" onclick="go('bnonline')">在线行情回测</button></div><h2>本地行情回测 · U本位历史行情 → Qlib</h2>
 <p>从公开接口下载成交K线、标记K线与历史资金费，保存快照后由Qlib原生执行循环运行自由代码策略。此流程不读取账户密钥，也不发送交易订单。</p>
 <form id="bnbt-form"><input type="hidden" name="market" value="usdm"><div class="fields">
 <div class="wide"><label for="bnbt-snapshot">本地行情快照</label><select id="bnbt-snapshot" name="snapshot_id"><option value="">下载公开历史行情并缓存到本地</option></select><p>选择已有快照可离线复用；交易对、周期与日期会按快照填入。</p></div>
 <div><label for="bnbt-env">历史行情来源</label><select name="environment" id="bnbt-env"><option value="live" ${v.environment==='live'?'selected':''}>正式公开行情 · 历史研究</option><option value="demo" ${v.environment==='demo'?'selected':''}>模拟盘行情 · 可能覆盖较短</option></select></div>
 ${input('symbol','USDT永续合约','text')}<div><label for="bnbt-interval">K线周期</label><select id="bnbt-interval" name="interval">${['5m','15m','1h'].map(x=>`<option ${v.interval===x?'selected':''}>${x}</option>`).join('')}</select></div>
 ${input('start','开始时间 / UTC','datetime-local')}${input('end','结束K线开始时间 / UTC','datetime-local')}
 ${input('cash','初始模拟资金 / USDT')}
 ${input('leverage','杠杆倍数')}${input('margin_fraction','最大逐仓保证金占权益比例')}${input('fee_rate','成交手续费率')}${input('slippage_bps','单边不利滑点 / 基点')}
 ${input('maintenance_rate','维持保证金率 / 静态研究假设')}${input('liquidation_fee','强平费率 / 静态研究假设')}
 ${bnCodePanel('bnbt',v)}</div>
 <p>当前支持单合约、逐仓、单向持仓，单次不超过31天。数量规则使用下载时快照；静态维持保证金、整仓强平及滑点属于研究模型，不复刻历史分档、全仓和ADL。策略参数和多空规则在代码中修改，支持同向分批加仓和减仓。</p>
 <div class="toolbar"><button type="submit">下载行情并用Qlib回测 →</button><button type="button" id="bnbt-jobs" class="secondary">查看任务与日志</button></div><p id="bnbt-submit" role="status"></p></form></section>
 <section class="card"><h2>合约回测记录</h2><div id="bnbt-runs">正在读取…</div></section><section class="card" id="bnbt-detail"><p>选择一份已完成记录，查看净值、保证金、成交及资金费。</p></section>`;
 $('#bnbt-form').oninput=bnBtCapture;$('#bnbt-form').onchange=bnBtCapture;
 bnCodeBind('bnbt',bnBtCapture);
 $('#bnbt-jobs').onclick=()=>{bnBtCapture();go('jobs')};
 $('#bnbt-form').onsubmit=async e=>{
  e.preventDefault();bnBtCapture();const submit=$('#bnbt-form').querySelector('button[type=submit]');submit.disabled=true;
  try{await start('binance_backtest',bnBtDraft);}
  catch(error){if(tab==='bnbacktest'&&g===bnBtGeneration){$('#bnbt-submit').textContent=error.message;submit.disabled=false;}}
 };
 try{
  const [out,stored]=await Promise.all([api('/api/binance/backtests',{}),api('/api/binance/snapshots',{})]);if(tab!=='bnbacktest'||g!==bnBtGeneration)return;
  const snapshots=stored.snapshots||[];
  $('#bnbt-snapshot').innerHTML='<option value="">下载公开历史行情并缓存到本地</option>'+snapshots.map(s=>`<option value="${esc(s.id)}">${esc(s.symbol)} · ${esc(s.freq)} · ${s.bars}根 · ${esc(s.id)}</option>`).join('');
  $('#bnbt-snapshot').value=v.snapshot_id||'';
  $('#bnbt-snapshot').onchange=()=>{
   const selected=snapshots.find(x=>x.id===$('#bnbt-snapshot').value);
   if(selected){
    const interval=({'5min':'5m','15min':'15m','60min':'1h'})[selected.freq];
    const step=({'5m':300000,'15m':900000,'1h':3600000})[interval];
    $('#symbol').value=selected.symbol;$('#bnbt-env').value=selected.environment;$('#bnbt-interval').value=interval;
    $('#start').value=new Date(selected.first_ms+(Number($('#history_bars').value)+1)*step).toISOString().slice(0,16);
    $('#end').value=new Date(selected.last_ms-step).toISOString().slice(0,16);
   }
   bnBtCapture();
  };
  $('#bnbt-runs').innerHTML=out.runs.length?'<div class="toolbar">'+out.runs.map(r=>`<button class="secondary" data-bnbt="${esc(r.id)}">${esc(r.symbol)} ${esc(r.interval)} · ${esc(r.start.slice(0,10))} · ${(r.net_return*100).toFixed(2)}%${r.liquidated?' · 强平':''}</button>`).join('')+'</div>':'尚无完成记录；启动回测后可在任务中心查看进度。';
  if(out.invalid_records.length)$('#bnbt-runs').innerHTML+='<p>有损坏结果记录已跳过。</p>';
  $('#page').querySelectorAll('[data-bnbt]').forEach(b=>b.onclick=()=>safe(()=>bnBtShow(b.dataset.bnbt,g)));
  if(out.runs.length)await bnBtShow(out.runs[0].id,g);
 }catch(e){if(tab==='bnbacktest'&&g===bnBtGeneration)$('#bnbt-runs').textContent=e.message;}
}
