const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const elements=new Map();const el=k=>{if(!elements.has(k))elements.set(k,{innerHTML:'',value:'',style:{},dataset:{},classList:{toggle(){}},querySelectorAll(){return []}});return elements.get(k)};
const ctx={console,structuredClone,setInterval(){},setTimeout(){},document:{querySelector:el,querySelectorAll:()=>[],body:{dataset:{},classList:{toggle(){}}}}};
vm.createContext(ctx);let app=fs.readFileSync('web/app.js','utf8');app=app.slice(0,app.indexOf("$('#refresh').onclick"));vm.runInContext(app,ctx);
vm.runInContext(fs.readFileSync('web/ml.js','utf8'),ctx);
const cp=require('child_process'),path=require('path');
const models=JSON.parse(cp.execFileSync(path.resolve('../.venv/Scripts/python.exe'),['-c','import json;from ml_registry import catalog;print(json.dumps(catalog()))'],{encoding:'utf8'}));
const configs=Object.fromEntries(models.map(m=>[m.id,{qlib_init:{provider_uri:'data/cn_day_history'},market:'csi300',benchmark:'SH000300',ml_segments:{train:['2014-01-01','2015-12-31'],valid:['2016-01-01','2016-12-31'],test:['2017-01-01','2018-12-31']},ml_parameters:Object.fromEntries(m.fields.map(f=>[f.key,f.default])),port_analysis_config:{strategy:{kwargs:{topk:50,n_drop:5}},backtest:{account:1000000,exchange_kwargs:{deal_price:'close',open_cost:.0005,close_cost:.0015,min_cost:5,limit_threshold:.095}}}}]));
const fixture={ml_models:models,ml_configs:configs,config:{qlib_init:{provider_uri:'data/cn_day_history'}},databases:[]};
ctx.fixture=fixture;
vm.runInContext("state=fixture;tab='config';mlCapture=()=>{}",ctx);
for(const model of fixture.ml_models){
 vm.runInContext(`mlSelected=${JSON.stringify(model.id)};renderMLConfig()`,ctx);
 const html=el('#page').innerHTML;
 assert(html.includes(`data-model="${model.id}"`));
 for(const f of model.fields)assert(html.includes(`name="param_${f.key}"`),model.id+' '+f.key);
 if(model.id==='ols')assert(!html.includes('name="param_num_boost_round"'));
 if(model.id==='hist')assert(html.includes('relation_source'));
 assert.equal(vm.runInContext('state.ml_models.length',ctx),14);
 assert(html.includes('name="evaluation_stage"'));assert(html.includes('name="holdout_start"'));assert(html.includes('已用于训练'));
}
vm.runInContext("mlDrafts.ridge=mlInitial('ridge');mlDrafts.lasso=mlInitial('lasso');mlDrafts.ridge.model_params.alpha=5",ctx);
assert.equal(vm.runInContext('mlDrafts.lasso.model_params.alpha',ctx),.001);
console.log('PASS: fourteen model pages, model-specific fields, relation input and isolated drafts');

vm.runInContext("state.databases=[{id:'bigquant',provider:'data/cn_day_history'}];mlSelected='lightgbm';renderMLConfig()",ctx);assert(el('#page').innerHTML.includes('本库逐日真实上下限价'));

ctx.formEntries={model_id:'ridge',param_alpha:'2',evaluation_stage:'final_holdout',holdout_start:'2024-01-02',holdout_end:'2024-12-27',train_start:'2018-01-02',train_end:'2019-12-27',valid_start:'2020-01-03',valid_end:'2020-12-28',test_start:'2021-01-05',test_end:'2021-12-31'};
ctx.FormData=class { [Symbol.iterator](){return Object.entries(ctx.formEntries)[Symbol.iterator]()} };
vm.runInContext("mlSelected='ridge'",ctx);const submitted=vm.runInContext('mlValues()',ctx);
assert.equal(submitted.ml_evaluation.stage,'final_holdout');assert.deepEqual(Array.from(submitted.ml_evaluation.holdout),['2024-01-02','2024-12-27']);assert.equal(submitted.model_params.alpha,'2');assert(!Object.hasOwn(submitted,'evaluation_stage'));assert(!Object.hasOwn(submitted,'holdout_start'));
console.log('PASS: final evaluation form serializes stage, dates and model parameters');
