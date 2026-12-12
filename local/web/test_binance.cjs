const fs=require('fs'),vm=require('vm'),assert=require('assert');
const nodes={};let controls=[],pending=[],mode='normal',calls=[];
function node(id){return nodes[id]||(nodes[id]={value:'',textContent:'',disabled:false,querySelectorAll:()=>controls});}
Object.defineProperty(node('#page'),'innerHTML',{set(html){
 this.html=html;controls=[];
 for(const m of html.matchAll(/<(input|button|select|form|div|p)[^>]*\bid="([^"]+)"[^>]*>/g)){
  const n=node('#'+m[2]);n.value=(m[0].match(/\bvalue="([^"]*)"/)||[])[1]||'';n.textContent='';n.innerHTML='';
  if(['input','button','select'].includes(m[1]))controls.push(n);
 }
},get(){return this.html;}});
const config={configured:false,proxy:'system',base_url:'https://demo-fapi.binance.com'};
const context={pages:{},tab:'binance',$:node,esc:x=>String(x??'').replace(/[<>]/g,c=>c==='<'?'&lt;':'&gt;'),table:x=>JSON.stringify(x),Date,
 api:async(path,value)=>{
  calls.push({path,value});
  if(mode==='defer'&&path.endsWith('/account'))return new Promise(resolve=>pending.push(resolve));
  if(path.endsWith('/config')||path.endsWith('/save'))return config;
  if(path.endsWith('/account'))return {market:'usdm',summary:{totalWalletBalance:'42'},balances:[],positions:[],can_trade:true};
  if(path.endsWith('/test'))return {message:'public only',authenticated:false,public_latency_ms:3};
 }};
vm.createContext(context);vm.runInContext(fs.readFileSync(__dirname+'/binance.js','utf8'),context);
async function flush(){await new Promise(resolve=>setImmediate(resolve));}
(async()=>{
 await context.pages.binance();
 assert(node('#page').innerHTML.includes('不会下单'));assert(node('#bn-saved').textContent.includes('尚未保存'));
 node('#bn-origin').value='demo';node('#bn-key').value='unitKey';node('#bn-secret').value='unitSecret';
 await node('#bn-form').onsubmit({preventDefault(){}});
 assert.equal(node('#bn-secret').value,'');assert.equal(node('#bn-key').value,'');
 const saved=calls.find(x=>x.path.endsWith('/save'));assert.equal(saved.value.environment,'demo');assert.equal(saved.value.api_secret,'unitSecret');
 mode='defer';const old=node('#bn-account').onclick();await flush();assert(node('#bn-env').disabled);
 context.tab='overview';await context.pages.binance();context.tab='binance';
 pending[0]({market:'usdm',summary:{totalWalletBalance:'OLD_ACCOUNT'},balances:[],positions:[]});await old;
 assert(!node('#bn-account-data').innerHTML.includes('OLD_ACCOUNT'));
 mode='normal';await node('#bn-account').onclick();assert(node('#bn-account-data').innerHTML.includes('42'));
 await node('#bn-test').onclick();assert(node('#bn-account-data').textContent.includes('还需保存密钥'));
 console.log('PASS: Binance profile binding, credential clearing, stale response isolation and read-only account display');
})().catch(e=>{console.error(e);process.exitCode=1});
