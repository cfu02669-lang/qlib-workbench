const fs=require('fs'),vm=require('vm'),assert=require('assert');
const nodes={},calls=[];let timers=[];
function node(id){return nodes[id]||(nodes[id]={innerHTML:'',textContent:'',disabled:false,querySelectorAll:()=>[]});}
const input={symbol:'BTCUSDT',interval:'1m',order_notional:'200',stop_action:'close',max_orders:'100',strategy_code:'def on_bar(context, state): return {"target": 0}',history_bars:'256'};
const context={tabs:{},pages:{},tab:'bnonline',$:node,esc:v=>String(v??''),field:(k,l)=>`<input name="${k}">${l}`,bnTable:r=>JSON.stringify(r),Date,
 clearTimeout(){},setTimeout(fn){timers.push(fn);return timers.length},FormData:class{*[Symbol.iterator](){yield*Object.entries(input)}},go(){},safe:f=>f(),
 api:async(path,payload)=>{calls.push({path,payload});return {ready:true,sessions:[],templates:[{id:'ai_grid',title:'AI网格',code:input.strategy_code}]}},start:async(kind,params)=>calls.push({kind,params})};
vm.createContext(context);vm.runInContext(fs.readFileSync(__dirname+'/binance_strategy.js','utf8'),context);vm.runInContext(fs.readFileSync(__dirname+'/binance_online.js','utf8'),context);
(async()=>{
 await context.pages.bnonline();let html=node('#page').innerHTML;
 for(const text of ['在线行情回测','模拟盘产生订单','停止时','等待新K线','逐仓'])assert(html.includes(text));
 assert(html.includes('textarea'));assert(html.includes('name="strategy_code"'));
 assert(html.includes('min="1" max="100" step="1"'));assert(html.includes('1～100笔'));
 for(const field of ['short_window','long_window','direction'])assert(!html.includes('name="'+field+'"'));
 assert(!html.includes('api_secret'));assert(!node('#bnon-start').disabled);
 await node('#bnon-form').onsubmit({preventDefault(){}});
 assert.equal(calls.find(x=>x.kind).kind,'binance_online');assert.equal(calls.find(x=>x.kind).params.stop_action,'close');
 assert.equal(calls.find(x=>x.kind).params.strategy_code,input.strategy_code);
 assert.equal(calls.find(x=>x.kind).params.max_orders,'100');
 const submitted=calls.filter(x=>x.kind).length;input.max_orders='101';await node('#bnon-form').onsubmit({preventDefault(){}});
 assert.equal(calls.filter(x=>x.kind).length,submitted);assert(node('#bnon-error').textContent.includes('1～100'));input.max_orders='20';
 assert(context.bnBacktestNav().includes('本地行情回测'));assert(context.bnBacktestNav().includes('在线行情回测'));
 context.api=async()=>({ready:false,sessions:[]});await context.pages.bnonline();assert(node('#bnon-start').disabled);assert(node('#bnon-ready').textContent.includes('不会使用正式盘'));
 context.tab='overview';const n=calls.length;await timers[0]();assert.equal(calls.length,n);
 console.log('PASS: local/online branches, demo-only readiness, trading start payload and polling cleanup');
})().catch(e=>{console.error(e);process.exitCode=1});
