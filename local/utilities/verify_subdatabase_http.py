"""Exercise both fixed-strategy pages' real HTTP job/result/export contracts."""
import json,time,urllib.request,urllib.error
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
BASE='http://127.0.0.1:8765'
def api(path,data=None):
 req=urllib.request.Request(BASE+path,data=json.dumps(data).encode() if data is not None else None,headers={'Content-Type':'application/json'})
 with urllib.request.urlopen(req,timeout=20) as response:return json.loads(response.read())
def main():
 state=api('/api/state');items=state['databases'];assert len(items)==2
 code=api('/api/strategy-library')[0]['code'];receipt={}
 for db in items:
  params={'database_id':db['id'],'provider':db['provider'],'code':code,'name':'双界面接口验收 MA5/MA20','stock':'SH601857','start':'2025-07-01','end':'2025-07-31','cash':100000,'benchmark':'SH000852'}
  job=api('/api/job',{'kind':'independent','params':params});assert job['database_id']==db['id']
  for _ in range(100):
   result=api('/api/log?id='+job['id'])
   if result['job']['status']!='running':break
   time.sleep(.5)
  assert result['job']['status']=='success',result['log'][-1500:]
  rid=result['result']['run_id'];detail=api('/api/independent-detail?id='+rid)
  assert detail['summary']['database_id']==db['id'] and len(detail['settlements'])==23 and len(detail['trades'])==2 and len(detail['quotes'])>0
  with urllib.request.urlopen(BASE+'/api/settlement-export?id='+rid+'&date=2025-07-16') as r:assert len(r.read())>100
  receipt[db['id']]={'job':job['id'],'run':rid,'database_id_verified':True,'daily_settlements':23,'trades':2,'candles_available':True,'daily_csv_export':True}
  print('HTTP job/results/export passed',db['id'],flush=True)
 bad={**params,'database_id':'legacy_three','provider':items[1]['provider']}
 try:api('/api/job',{'kind':'independent','params':bad})
 except urllib.error.HTTPError as e:assert e.code==400
 else:raise AssertionError('HTTP accepted mismatched database')
 dest=ROOT/'audits/two_subdatabases_20261108/http_verification.json';dest.write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf-8')
if __name__=='__main__':main()
