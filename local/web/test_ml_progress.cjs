const fs=require('fs'),vm=require('vm'),assert=require('assert');
const src=fs.readFileSync(__dirname+'/app.js','utf8');
const nodes={'#log':{before(n){nodes['#jobProgress']=n},scrollHeight:0},'#jobStatus':{},'#jobResult':{}};
const context={currentJob:null,tab:'jobs',$:s=>nodes[s],document:{createElement:()=>({})},status:s=>s,esc:s=>String(s),api:async()=>({job:{status:'running',progress:{title:'生成特征样本',detail:'已读取10/300只股票'}},log:'real log'})};
vm.createContext(context);vm.runInContext(src.slice(src.indexOf('async function watch(id)'),src.indexOf('async function cancel(id)')),context);
(async()=>{await context.watch('test');assert(nodes['#jobProgress'].textContent.includes('10/300'));assert(nodes['#jobStatus'].innerHTML.includes('生成特征样本'));context.api=async()=>({job:{status:'cancelled'},log:'old task'});await context.watch('test');assert.equal(nodes['#jobStatus'].innerHTML,'cancelled');assert.equal(nodes['#jobProgress'].textContent,'');console.log('PASS: live stage detail and cancelled/legacy task display');})().catch(e=>{console.error(e);process.exitCode=1});
