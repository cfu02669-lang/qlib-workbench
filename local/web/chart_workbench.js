/* Fixed-strategy chart/engine linkage; all displayed values come from saved runs. */
const ptMinuteCache=new Map(),ptMinuteRequests=new Map();
let ptFollowDayTimer=0;
const ptTimeKey=time=>String(time||'').replace(' ','T').slice(0,19);
function ptHasMinutes(detail=iw.detail){return ['1min','5min'].includes(detail?.summary.execution_frequency)}
function ptFollowDay(day){
  const target=ptHasMinutes()?'minute':'settlement';
  if(iw.date===day&&iw.detailTab===target)return;
  clearTimeout(ptFollowDayTimer);iw.date=day;iw.detailTab=target;
  if(target!=='minute'||ptMinuteCache.has(iw.runId+'|'+day)){ptDetails();return}
  const id=iw.runId;
  ptFollowDayTimer=setTimeout(()=>{if(ptPage()&&iw.runId===id&&iw.date===day&&iw.detailTab===target)ptDetails()},90);
}
function ptCharts(){
  if(!$('#pt-charts')||!iw.detail)return;
  const d=iw.detail,id=iw.runId;let net=1,bench=1;
  const strategy=[],baseline=[];
  d.report.forEach(row=>{net*=1+Number(row.return||0)-Number(row.cost||0);bench*=1+Number(row.bench||0);strategy.push(net-1);baseline.push(bench-1)});
  const indices=new Map(d.report.map((r,i)=>[r.datetime.slice(0,10),i]));
  const quotes=new Map(d.quotes.map(q=>[String(q.datetime).slice(0,10),q]));
  const candles=d.report.map(r=>quotes.get(r.datetime.slice(0,10))||null);
  const allMarket=d.summary.universe_mode==='all';
  const hasQuotes=!allMarket&&candles.some(c=>c&&Number.isFinite(c.close)&&c.close>0);
  const markers=iw.showTrades?d.trades.filter(t=>t.adjusted_qty>0&&indices.has(t.date)).map(t=>({...t,index:indices.get(t.date)})):[];
  const lines=[{label:'策略收益',values:strategy,color:'#f2ca55'}];
  if(iw.showBenchmark&&d.performance.benchmark_return!==null)lines.push({label:'基准收益',values:baseline,color:'#d68c6c'});
  const panes=[];
  if(iw.showCandles&&hasQuotes)panes.push({type:'candles',label:'标的日K · 复权价',height:150,candles,markers});
  panes.push({label:'策略收益'+(lines.length>1?' / 基准收益':''),height:100,series:lines,percent:true,markers:panes.length?[]:markers});
  panes.push({type:'bars',label:'每日盈亏 / 元',height:65,series:[{values:d.settlements.map(s=>s.daily_pnl)}]});
  panes.push({type:'bars',label:'日末持仓市值 / 元',height:65,series:[{values:d.settlements.map(s=>s.market_value)}]});
  $('#pt-charts').className='';
  PTChart.mount($('#pt-charts'),{key:'daily|'+id,rows:d.report,panes,label:'固定策略日K与收益图（滚轮缩放、拖动平移）',
    readout:(_,i)=>` · 策略 ${ptPct(strategy[i])}`,
    onHover:row=>{if(ptPage()&&iw.runId===id)ptFollowDay(row.datetime.slice(0,10))},
    onClick:row=>{ptFollowDay(row.datetime.slice(0,10));ptDetails()}});
  $('#pt-result-note').textContent=`当前结果：${d.summary.settings.start} — ${d.summary.settings.end} · ${allMarket?'全市场共享资金组合 · '+d.summary.universe_count+'只':d.summary.stock} · ${d.summary.signal_description||'日均线信号'} / ${d.summary.execution_frequency||'day'}撮合。滚轮以指针位置缩放，按住拖动平移，双击或“全部”重置。指针所在日期联动下方${ptHasMinutes(d)?'分钟K线与引擎日内记录':'每日交割单'}。`;
  $('#pt-candles').disabled=!hasQuotes;
}
async function ptLoadMinuteDay(id,day){
  const key=id+'|'+day;
  if(ptMinuteCache.has(key))return ptMinuteCache.get(key);
  if(!ptMinuteRequests.has(key)){
    const request=api('/api/minute-detail?id='+encodeURIComponent(id)+'&date='+day).then(value=>{
      ptMinuteCache.set(key,value);if(ptMinuteCache.size>40)ptMinuteCache.delete(ptMinuteCache.keys().next().value);return value;
    }).finally(()=>ptMinuteRequests.delete(key));
    ptMinuteRequests.set(key,request);
  }
  return ptMinuteRequests.get(key);
}
async function ptMinuteDetails(){
  const d=iw.detail,id=iw.runId;
  if(!ptHasMinutes(d)){$('#pt-detail').innerHTML='<p>此结果是日频或旧记录，没有分钟执行明细。</p>';return}
  const day=iw.date||d.settlements[0]?.date;
  const key=id+'|'+day;
  if(!ptMinuteCache.has(key)){
    $('#pt-detail').innerHTML=ptDateTools()+'<div class="pt-no-data">正在读取该日引擎记录…</div>';
    if($('#pt-date'))$('#pt-date').onchange=e=>{iw.date=e.target.value;ptDetails()};
  }
  let data;
  try{data=await ptLoadMinuteDay(id,day)}catch(error){
    if(iw.runId===id&&iw.date===day&&iw.detailTab==='minute')$('#pt-detail').innerHTML=ptDateTools()+`<p>分钟记录读取失败：${esc(error.message)}</p>`;
    return;
  }
  if(iw.runId!==id||iw.detailTab!=='minute'||iw.date!==day||!ptPage())return;
  const rows=data.rows,daily=d.settlements.find(s=>s.date===day);
  if(!rows.length||!daily){$('#pt-detail').innerHTML=ptDateTools()+'<p>该日期没有引擎分钟记录。</p>';return}
  const timeIndex=new Map(rows.map((r,i)=>[ptTimeKey(r.datetime),i]));
  const tradesByTime=new Map();
  for(const trade of d.trades.filter(t=>t.date===day)){
    const time=ptTimeKey(trade.time);if(!tradesByTime.has(time))tradesByTime.set(time,[]);tradesByTime.get(time).push(trade);
  }
  const markers=iw.showTrades?d.trades.filter(t=>t.date===day&&t.adjusted_qty>0&&timeIndex.has(ptTimeKey(t.time))).map(t=>({...t,index:timeIndex.get(ptTimeKey(t.time))})):[];
  const base=daily.opening_equity;
  const values=rows.map(row=>Number.isFinite(row.account)?row.account/base-1:null);
  const engineTable=`<div class="scroll pt-minute-records" aria-label="引擎日内回测记录表"><table><thead><tr><th>时间</th><th>总资产</th><th>现金</th><th>持仓市值</th><th>累计费用</th><th>开(复权)</th><th>高(复权)</th><th>低(复权)</th><th>收(复权)</th><th>成交量(复权)</th><th>实际成交</th></tr></thead><tbody>${rows.map((row,index)=>{
    const trades=tradesByTime.get(ptTimeKey(row.datetime))||[];
    return `<tr data-minute-index="${index}" tabindex="0" aria-label="${esc(ptTimeKey(row.datetime).replace('T',' '))}引擎记录"><td>${esc(row.datetime.slice(11,19))}</td><td>${ptMoney(row.account)}</td><td>${ptMoney(row.cash)}</td><td>${ptMoney(row.value)}</td><td>${ptMoney(row.total_cost)}</td><td>${ptNum(row.open,4)}</td><td>${ptNum(row.high,4)}</td><td>${ptNum(row.low,4)}</td><td>${ptNum(row.close,4)}</td><td>${ptNum(row.volume,4)}</td><td>${trades.filter(t=>t.adjusted_qty>0).map(t=>t.side==='buy'?'买入':'卖出').join(' / ')||'—'}</td></tr>`;
  }).join('')}</tbody></table></div>`;
  $('#pt-detail').innerHTML=ptDateTools()+`<p>${esc(day)} · ${esc(d.summary.execution_frequency)}撮合 · MA5/MA20按交易日计算。鼠标移到哪根K线，下方引擎记录就跟随到该时刻；滚轮缩放，拖动查看前后区间。5分钟时间为源K线结束标签。</p><div class="pt-link-actions">${ptArtifact('minute_report.csv','下载分钟账户记录')} ${ptArtifact('minute_quotes.csv','下载分钟行情')} ${ptArtifact('trades.csv','下载带时间的成交')}</div><div id="pt-minute-chart"></div><section id="pt-minute-engine" class="pt-minute-engine"><h3>引擎日内回测记录 · <time id="pt-minute-current-time"></time></h3><div id="pt-minute-current" class="pt-ledger-kpis"></div><div id="pt-minute-trades" class="pt-explanation"></div>${engineTable}</section>`;
  if($('#pt-date'))$('#pt-date').onchange=e=>{iw.date=e.target.value;ptDetails()};
  const host=$('#pt-minute-chart'),scroller=$('.pt-minute-records');
  const tableRows=Array.from(scroller.querySelectorAll('tbody tr'));
  let selected=-1,controller;
  function selectRecord(index,fromTable=false){
    if(iw.runId!==id||iw.date!==day||iw.detailTab!=='minute'||!host.isConnected||index<0||index>=rows.length)return;
    if(selected===index){if(fromTable)controller.revealIndex(index,false);return;}
    if(selected>=0){tableRows[selected].classList.remove('pt-minute-selected');tableRows[selected].setAttribute('aria-selected','false')}
    selected=index;
    const row=rows[index],time=ptTimeKey(row.datetime),element=tableRows[index];
    element.classList.add('pt-minute-selected');element.setAttribute('aria-selected','true');
    $('#pt-minute-current-time').textContent=time.replace('T',' ');
    $('#pt-minute-engine').dataset.selectedTime=row.datetime;
    const metrics=[['总资产',row.account],['可用现金',row.cash],['持仓市值',row.value],['累计费用',row.total_cost],['本日盈亏',Number.isFinite(row.account)?row.account-base:null],['本K线收盘价(复权)',row.close]];
    $('#pt-minute-current').innerHTML=metrics.map(([label,value])=>`<div><small>${label}</small><strong>${ptMoney(value)}</strong></div>`).join('');
    const orders=tradesByTime.get(time)||[],filled=orders.filter(t=>t.adjusted_qty>0);
    $('#pt-minute-trades').textContent=filled.length?filled.map(t=>`实际${t.side==='buy'?'买入':'卖出'} ${t.symbol} ${ptNum(t.quantity,0)}股，原始成交价 ${ptNum(t.price,4)}元，费用 ${ptMoney(t.fee)}。${t.status==='partial'?'部分成交。':''} ${t.reason||''}`).join(' '):'本K线无实际成交。'+(orders.length?` 引擎记录${orders.length}笔未成交订单。`:'');
    if(fromTable)controller.revealIndex(index,false);
    else{
      const scrollBox=scroller.getBoundingClientRect(),rowBox=element.getBoundingClientRect(),headHeight=scroller.querySelector('thead').getBoundingClientRect().height;
      if(rowBox.top<scrollBox.top+headHeight||rowBox.bottom>scrollBox.bottom)scroller.scrollTop+=rowBox.top-scrollBox.top-scroller.clientHeight*.45;
    }
  }
  const panes=[{type:'candles',label:'分钟K线 · 复权价',height:135,candles:rows,markers},
    {label:'分钟账户收益 · 相对本日日初',height:65,percent:true,series:[{values,color:'#f2ca55'}]},
    {type:'bars',label:'源分钟成交量 · 复权单位',height:35,series:[{values:rows.map(row=>row.volume)}]}];
  controller=PTChart.mount(host,{key:'minute|'+key,rows,panes,minute:true,label:'日内分钟K线图（缩放、拖动、指针联动引擎记录）',
    readout:row=>` · 总资产 ${ptMoney(row.account)} · 现金 ${ptMoney(row.cash)}`,
    onHover:(_,index)=>selectRecord(index)});
  scroller.addEventListener('pointerover',event=>{const row=event.target.closest('[data-minute-index]');if(row)selectRecord(Number(row.dataset.minuteIndex),true)});
  scroller.addEventListener('focusin',event=>{const row=event.target.closest('[data-minute-index]');if(row)selectRecord(Number(row.dataset.minuteIndex),true)});
  const first=markers[0]?.index??0;controller.selectIndex(first,false);selectRecord(first);
}
