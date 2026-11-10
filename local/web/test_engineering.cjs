const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const elements=new Map();
function el(key){if(!elements.has(key))elements.set(key,{value:'',innerHTML:'',textContent:'',dataset:{},style:{},classList:{toggle(){}},querySelectorAll(){return []}});return elements.get(key)}
const ctx={document:{querySelector:el,querySelectorAll:()=>[],body:{dataset:{},classList:{toggle(){}}}},console,setInterval(){},setTimeout(){},structuredClone,Date,Number,Math,Error,Promise};
vm.createContext(ctx);
let app=fs.readFileSync('web/app.js','utf8');app=app.slice(0,app.indexOf("$('#refresh').onclick"));vm.runInContext(app,ctx);
vm.runInContext(fs.readFileSync('web/independent.js','utf8'),ctx);
const run=source=>vm.runInContext(source,ctx);
run(`tab='results';toast=()=>{};ptCapture=()=>{};ptPage=()=>false;renderIndependentWorkspace=()=>{};
iw=iwWorkspaces.legacy_three;iw.branch='free';iw.sid='saved';iw.name='Original';iw.code='version A';iw.dirty=true;
state={databases:[{id:'legacy_three',provider:'/legacy'}]};`);
async function main(){
 let complete;
 const pending=new Promise(resolve=>complete=resolve);
 let submitted;
 ctx.api=async(url,body)=>{
  if(url==='/api/strategy-save'){submitted=body;return pending}
  if(url==='/api/strategy-library')return [{id:'saved',name:'Original',code:'version A'},{id:'another',name:'Another',code:'pass'}];
  throw Error(url);
 };
 const saving=run('ptSave()');
 await assert.rejects(run('ptSave()'),/正在保存/);
 run("iw.code='version B';ptEdited()");complete({id:'saved'});await saving;
 assert.equal(submitted.code,'version A');assert.equal(run('iw.code'),'version B');assert.equal(run('iw.dirty'),true);
 assert.equal(run('iw.saving'),false);
 assert.equal(run('iwWorkspaces.bigquant.library.length'),2);
 assert.equal(run('iwWorkspaces.legacy_three.library===iwWorkspaces.bigquant.library'),true);

 // Normal save still clears the marker when exactly the submitted revision completes.
 ctx.api=async(url,body)=>url==='/api/strategy-save'?{id:'saved'}:[{id:'saved',name:body?.name||'Original',code:'version B'}];
 await run('ptSave()');assert.equal(run('iw.dirty'),false);

 const snapshot={name:'Historical',settings:{stock:'SH601857',risk:.4,start:'2018-01-01',end:'2018-12-31'},
  code:"class Strategy: pass\nBACKTEST_CONFIG = {'strategy_kwargs': {'stock': 'SH601857', 'risk_degree': .4}}\n",migrated:true,
  provenance:{run_id:'local:historical',migrated_from_form:true}};
 run("iw.runId='local:historical';iw.detail={};iw.dirty=false");
 ctx.api=async url=>{assert(url.startsWith('/api/strategy-snapshot?id='));return snapshot};
 await run('ptRestore()');assert(run('iw.code').includes('SH601857'));assert.equal(run('iw.snapshotProvenance.run_id'),'local:historical');
 assert(!Object.hasOwn(run('ptRequestParams()'),'stock')); // Historical params live in visible code, never a hidden form.

 // A slow snapshot request must not replace code typed while it was in flight.
 run("iw.dirty=false;iw.sid='';iw.code='before loading'");
 let finishSnapshot;const waiting=new Promise(resolve=>finishSnapshot=resolve);ctx.api=()=>waiting;
 const restoring=run('ptRestore()');run("iw.code='new edit';ptEdited()");finishSnapshot(snapshot);await restoring;
 assert.equal(run('iw.code'),'new edit');assert.equal(run('iw.dirty'),true);
 console.log('PASS: save revisions, concurrent-save guard, shared library invalidation, snapshot migration and in-flight edit protection');
}
main().catch(error=>{console.error(error);process.exitCode=1});
