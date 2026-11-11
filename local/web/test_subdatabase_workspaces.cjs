const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const files=['app.js','independent.js'];
const elements=new Map();
function el(selector){if(!elements.has(selector))elements.set(selector,{innerHTML:'',textContent:'',value:'',style:{},dataset:{},classList:{toggle(){}},querySelectorAll(){return []}});return elements.get(selector)}
const body={dataset:{},classList:{toggle(){}}};
const ctx={document:{querySelector:el,querySelectorAll:()=>[],body},console,setInterval(){},setTimeout(){},structuredClone,Date,Number,Math,Error,Promise};
vm.createContext(ctx);
let app=fs.readFileSync('web/app.js','utf8');app=app.slice(0,app.indexOf("$('#refresh').onclick"));vm.runInContext(app,ctx);
vm.runInContext(fs.readFileSync('web/independent.js','utf8'),ctx);
vm.runInContext(`state={databases:[{id:'legacy_three',name:'三来源整合库',provider:'/legacy',sources:['历史原库','CSMAR','CNRDS'],first_day:'2009-01-05',last_day:'2026-09-30'},{id:'bigquant',name:'BigQuant 独立库',provider:'/bigquant',sources:['BigQuant'],first_day:'2016-11-07',last_day:'2026-11-06'}],runs:[{id:'legacy-result',source:'local',database_id:'legacy_three'},{id:'bigquant-result',source:'local',database_id:'bigquant'},{id:'archive-result',source:'local',database_id:'historical'}],config:{qlib_init:{provider_uri:'/mixed'}}};iwModes.legacy_three=iwModes.bigquant='free';ptLibrary=ptLines=ptBind=ptSummary=ptDetails=ptCharts=()=>{};ptSelectRun=async()=>{};toast=()=>{};for(const w of Object.values(iwWorkspaces)){w.code='shared code';w.library=[{id:'ma5_20',name:'双均线',code:'shared code',builtin:true},{id:'rsi_wilder',name:'RSI Wilder',code:'RSI code',builtin:true,strategy_kind:'rsi'}]}`,ctx);
async function run(){
 vm.runInContext("tab='results'",ctx);await vm.runInContext('renderIndependentWorkspace()',ctx);
 let html=el('#page').innerHTML;assert(html.includes('data-database="legacy_three"'));assert(html.includes('三来源整合库'));assert(!html.includes('<details class="pt-settings">'));assert(!html.includes('data-pt-setting="stock"'));assert(!html.includes('data-pt-setting="short_window"'));assert(!html.includes('data-pt-setting="risk"'));assert(!html.includes('data-pt-setting="deal_price"'));
 assert.deepEqual(Array.from(vm.runInContext('ptRunList().map(r=>r.id)',ctx)),['legacy-result']);
 vm.runInContext("iw.params.cash=123456;tab='bigquantresults'",ctx);await vm.runInContext('renderIndependentWorkspace()',ctx);
 html=el('#page').innerHTML;assert(html.includes('data-database="bigquant"'));assert(html.includes('BigQuant 独立库'));assert(!html.includes('<details class="pt-settings">'));assert.equal(vm.runInContext('iw.params.cash',ctx),1000000);
 assert.deepEqual(Array.from(vm.runInContext('ptRunList().map(r=>r.id)',ctx)),['bigquant-result']);
 vm.runInContext("tab='results';ptActivate()",ctx);assert.equal(vm.runInContext('iw.params.cash',ctx),123456);
 let finishJob;const pending=new Promise(r=>finishJob=r);ctx.api=async(url,data)=>{if(url==='/api/job'){assert.equal(data.params.database_id,'legacy_three');assert.equal(data.params.provider,'/legacy');for(const field of ['stock','short_window','long_window','risk','deal_price','open_cost','close_cost','min_cost','limit_threshold','rsi_window'])assert(!Object.hasOwn(data.params,field),field+' must be defined by code');return pending}throw Error(url)};
 vm.runInContext('ptCapture=()=>{}',ctx);const request=vm.runInContext('ptStart()',ctx);
 vm.runInContext("tab='bigquantresults';ptActivate()",ctx);finishJob({id:'job-in-legacy',status:'running'});await request;
 assert.equal(vm.runInContext('iwWorkspaces.legacy_three.job.id',ctx),'job-in-legacy');assert.equal(vm.runInContext('iwWorkspaces.bigquant.job',ctx),null);
 vm.runInContext("go=t=>{tab=t;ptActivate()};iwWorkspaces.legacy_three.job=null;ptCopyToOther()",ctx);
 assert.equal(vm.runInContext('iw.databaseId',ctx),'legacy_three');assert.equal(vm.runInContext('iw.params.provider',ctx),'/legacy');assert.equal(vm.runInContext('iw.params.database_id',ctx),'legacy_three');
 vm.runInContext("iwModes.legacy_three='classic';tab='results';ptActivate();iw.code=null",ctx);await vm.runInContext('renderIndependentWorkspace()',ctx);
 html=el('#page').innerHTML;assert(html.includes('data-branch="classic"'));assert(html.includes('经典策略回测'));assert(html.includes('自由代码策略回测'));assert(!html.includes('RSI窗口'));assert(html.includes('readonly aria-readonly="true" spellcheck'));assert.equal(vm.runInContext('iw.params.risk',ctx),.95);
 assert(html.includes('<details class="pt-settings">'));assert(html.includes('data-pt-setting="short_window"'));assert(html.includes('value="/legacy"'));
 assert.equal(vm.runInContext('iw.sid',ctx),'ma5_20');
 assert.deepEqual(Array.from(vm.runInContext('ptChoices().map(s=>s.id)',ctx)),['ma5_20']);
 vm.runInContext('iw.params.short_window=7',ctx);vm.runInContext("iwModes.legacy_three='free';ptActivate()",ctx);assert.equal(vm.runInContext('iw.params.short_window',ctx),5);
 vm.runInContext("iwModes.legacy_three='classic';ptActivate()",ctx);assert.equal(vm.runInContext('iw.params.short_window',ctx),7);
 vm.runInContext("iwModes.bigquant='classic';tab='bigquantresults';ptActivate()",ctx);
 assert.equal(vm.runInContext('iw.sid',ctx),'ma5_20');
 assert.deepEqual(Array.from(vm.runInContext('ptChoices().map(s=>s.id)',ctx)),['ma5_20']);
 assert.equal(vm.runInContext('ptRunList().length',ctx),0);
 assert(vm.runInContext('ptSettings()',ctx).includes('逐日真实限价'));assert(!vm.runInContext('ptSettings()',ctx).includes('data-pt-setting="limit_threshold"'));
 console.log('PASS: two page templates, bound readonly providers, isolated params, result filters, async job ownership, parameter copy');
}
run().catch(e=>{console.error(e);process.exitCode=1});
