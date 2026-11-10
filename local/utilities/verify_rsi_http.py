import json,time,urllib.request,urllib.error
from pathlib import Path
root=Path.cwd();base='http://127.0.0.1:8765'
def api(path,data=None):
 req=urllib.request.Request(base+path,data=json.dumps(data).encode() if data is not None else None,headers={'Content-Type':'application/json'})
 with urllib.request.urlopen(req,timeout=20) as f:return json.loads(f.read())
state=api('/api/state');db=next(d for d in state['databases'] if d['id']=='bigquant');library=api('/api/strategy-library');code=next(d['code'] for d in library if d['id']=='rsi_wilder');result={}
for branch in ['classic','free']:
 settings={'database_id':'bigquant','provider':db['provider'],'strategy_branch':branch,'strategy_id':'rsi_wilder','code':code,'name':'RSI 自由代码接口验收','stock':'SH601857','start':'2018-01-01','end':'2018-12-31','benchmark':'SH000852','cash':100000,'risk':1,'rsi_history_start':'2017-01-01'}
 job=api('/api/job',{'kind':'independent','params':settings})
 for _ in range(100):
  log=api('/api/log?id='+job['id'])
  if log['job']['status']!='running':break
  time.sleep(.4)
 assert log['job']['status']=='success',log['log'][-1500:]
 rid=log['result']['run_id'];detail=api('/api/independent-detail?id='+rid)
 assert detail['summary']['strategy_kind']=='rsi' and detail['summary']['strategy_branch']==branch
 assert len(detail['settlements'])==243 and len(detail['trades'])==5
 assert detail['settlements'][0]['signal']['signal']=='hold'
 result[branch]={'run':rid,'return':detail['performance']['net_return'],'days':len(detail['settlements']),'trades':len(detail['trades']),'pit':detail['summary']['pit_signal_timing']['status']}
 with urllib.request.urlopen(base+'/api/artifact?id='+rid+'&name=rsi_signals.csv') as f:assert len(f.read())>5000
 with urllib.request.urlopen(base+'/api/settlement-export?id='+rid+'&date=2018-03-30') as f:assert len(f.read())>100
print(json.dumps(result,ensure_ascii=False,indent=2));assert abs(result['classic']['return']-result['free']['return'])<1e-12
(root/'audits/rsi_classic_20261110/http_verification.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
