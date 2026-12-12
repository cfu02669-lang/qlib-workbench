const fs=require('fs'),vm=require('vm'),assert=require('assert');
const nodes={},calls=[];
function node(id){return nodes[id]||(nodes[id]={innerHTML:'',textContent:'',value:'',disabled:false,querySelector:()=>node('#submit'),querySelectorAll:()=>[]});}
const values={environment:'live',market:'usdm',symbol:'BTCUSDT',interval:'1h',start:'2026-10-01T00:00',end:'2026-10-02T00:00',cash:'10000',leverage:'2',strategy_code:'def on_bar(context, state): return {"target": 0}',history_bars:'256'};
const context={tabs:{},pages:{},tab:'bnbacktest',$:node,esc:x=>String(x??''),field:(k,label,val,type)=>`<label>${label}<input name="${k}" type="${type}" value="${val}"></label>`,
 table:x=>JSON.stringify(x),bnTable:(r)=>JSON.stringify(r),Date,FormData:class{*[Symbol.iterator](){yield*Object.entries(values)}},
 api:async(path,body)=>{calls.push({path,body});return {runs:[],invalid_records:[],snapshots:[],templates:[{id:'ai_grid',title:'AI网格',code:values.strategy_code}]}},start:async(kind,params)=>calls.push({kind,params}),go:()=>{},safe:async f=>f()};
vm.createContext(context);vm.runInContext(fs.readFileSync(__dirname+'/binance_strategy.js','utf8'),context);vm.runInContext(fs.readFileSync(__dirname+'/binance_backtest.js','utf8'),context);
(async()=>{
 await context.pages.bnbacktest();const html=node('#page').innerHTML;
 assert(context.tabs.bnbacktest.includes('币安回测'));
 for(const label of ['逐仓','维持保证金','资金费','不读取账户密钥','自由代码策略','textarea','name="strategy_code"'])assert(html.includes(label));
 for(const field of ['short_window','long_window','direction'])assert(!html.includes('name="'+field+'"'));
 assert(!html.includes('api_secret'));assert(!html.includes('api_key'));
 await node('#bnbt-form').onsubmit({preventDefault(){}});
 const job=calls.find(x=>x.kind);assert.equal(job.kind,'binance_backtest');assert.equal(job.params.environment,'live');assert.equal(job.params.leverage,'2');
 assert.equal(job.params.strategy_code,values.strategy_code);assert.equal(job.params.history_bars,'256');
 assert(calls.some(x=>x.path==='/api/binance/backtests'));assert(!calls.some(x=>x.path==='/api/job'&&x.body?.kind==='backtest'));
 const chart=context.bnBtChart([{equity:900},{equity:1100}],1000);
 assert(chart.includes('900.00'));assert(chart.includes('1100.00'));assert(chart.includes('未实现盈亏'));
 const defaults=context.bnBtInitial();assert.equal(defaults.environment,'live');assert.equal(defaults.interval,'1h');assert(defaults.end.endsWith(':00'));
 console.log('PASS: native futures backtest form, credential-free job payload and independent equity display');
})().catch(e=>{console.error(e);process.exitCode=1});
