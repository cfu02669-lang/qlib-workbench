"""Real-engine and isolated HTTP acceptance for the engineering fixes."""
from pathlib import Path
import importlib.util
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

import psutil

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'web')]
AUDIT=ROOT/'audits/software_fixes_20261111'
AUDIT.mkdir(parents=True,exist_ok=True)
from storage import atomic_json,atomic_text
from snapshots import load_snapshot
from independent import normalize,result_detail
from run_dual_ma import execute
from subdatabases import database


def http(base,path,data=None):
    body=None if data is None else json.dumps(data).encode()
    request=urllib.request.Request(base+path,data=body,headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(request,timeout=20) as response:return json.load(response)


def server_fixture():
    script=AUDIT/'http_fixture.py'
    atomic_text(script,'''from pathlib import Path
import json,os,sys
root=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(root),str(root/'web')]
import server,independent
from job_manager import recover_jobs
server.JOBS=Path(sys.argv[1]);server.JOBS.mkdir(parents=True,exist_ok=True)
independent.LIB=server.JOBS/'library';independent.LIB.mkdir(exist_ok=True)
recover_jobs(server.JOBS)
service=server.ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
print(json.dumps({'pid':os.getpid(),'port':service.server_address[1]}),flush=True)
service.serve_forever()
''')
    jobs=AUDIT/'http_jobs';jobs.mkdir(exist_ok=True)
    child=subprocess.Popen([sys.executable,str(script),str(jobs)],stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,text=True,encoding='utf-8',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    while True:
        line=child.stdout.readline()
        if not line:raise RuntimeError('Isolated service failed to start')
        try:
            info=json.loads(line)
            if 'port' in info:break
        except ValueError:pass
    return child,info,'http://127.0.0.1:'+str(info['port'])


def stop_fixture(child,info):
    try:
        process=psutil.Process(info['pid'])
        assert str(AUDIT/'http_fixture.py') in process.cmdline()
        process.kill();process.wait(timeout=5)
    except psutil.NoSuchProcess:pass
    child.wait(timeout=5);child.stdout.close()


def verify_http():
    first=None;second=None;job=None
    try:
        first,first_info,base=server_fixture()
        # The constructor delay makes the recovery/cancellation test deterministic.
        code='''import time
from qlib.strategy.base import BaseStrategy
from qlib.backtest.decision import TradeDecisionWO
class Strategy(BaseStrategy):
    def __init__(self):
        self.stock='SH601857'
        time.sleep(30)
        super().__init__()
    def generate_trade_decision(self,execute_result=None):
        return TradeDecisionWO([],self)
'''
        job=http(base,'/api/job',{'kind':'independent','params':{
            'strategy_branch':'free','database_id':'bigquant','provider':database('bigquant')['provider'],
            'name':'工程验收-任务恢复','code':code,'start':'2018-01-01','end':'2018-01-12',
            'cash':100000.,'benchmark':'SH000852','freq':'day'}})
        directory=AUDIT/'http_jobs'/job['id']
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            meta=http(base,'/api/log?id='+job['id'])['job']
            if meta.get('heartbeat'):break
            time.sleep(.2)
        else:raise AssertionError('worker did not start')
        worker_pid=meta['pid']
        stop_fixture(first,first_info);first=None
        assert psutil.pid_exists(worker_pid)
        second,second_info,base=server_fixture()
        state=http(base,'/api/state')
        recovered=next(j for j in state['jobs'] if j['id']==job['id'])
        assert recovered['status']=='running'
        assert http(base,'/api/log?id='+job['id'])['job']['status']=='running'
        try:http(base,'/api/job',{'kind':'query','params':{}})
        except urllib.error.HTTPError as error:
            assert error.code==400
        else:raise AssertionError('second task was allowed while recovered worker was alive')
        http(base,'/api/cancel',{'id':job['id']})
        assert http(base,'/api/log?id='+job['id'])['job']['status']=='cancelled'
        assert next(j for j in http(base,'/api/state')['jobs'] if j['id']==job['id'])['status']=='cancelled'
        assert not psutil.pid_exists(worker_pid)

        bad=AUDIT/'http_jobs/broken';bad.mkdir(exist_ok=True);atomic_text(bad/'job.json','{')
        atomic_text(AUDIT/'http_jobs/library/broken.json','{')
        library=http(base,'/api/strategy-library');assert any(s['id']=='ma5_20' for s in library)
        state=http(base,'/api/state');assert any(j['status']=='invalid' for j in state['jobs'])
        assert len(state['warnings'])>=2
        return {'recovered_worker':True,'duplicate_task_rejected':True,'cancel_after_restart':True,
                'state_and_log_consistent':True,'bad_records_isolated':True}
    finally:
        if job:
            from job_manager import cancel_job,worker_process,job_state
            directory=AUDIT/'http_jobs'/job['id']
            if directory.exists() and worker_process(job_state(directory),directory):cancel_job(directory)
        if first:stop_fixture(first,first_info)
        if second:stop_fixture(second,second_info)


def verify_engine():
    legacy=ROOT/'results/bigquant/dual_ma_20261110_173355_158251'
    snapshot=load_snapshot(legacy,'local:'+legacy.name)
    source=AUDIT/'migrated_rsi.py';atomic_text(source,snapshot['code'])
    original=json.loads((legacy/'summary.json').read_text(encoding='utf-8'))
    request={**original['settings'],'strategy_branch':'free','code':snapshot['code'],
             'snapshot_provenance':snapshot['provenance']}
    settings=normalize(request);settings.pop('code')
    replay=execute(settings,source,AUDIT/'rsi_replay')
    before=json.loads((legacy/'trades.json').read_text(encoding='utf-8'))
    after=json.loads((AUDIT/'rsi_replay/trades.json').read_text(encoding='utf-8'))
    assert replay['stock']==original['stock']
    assert abs(replay['net_return']-original['net_return'])<1e-10
    for key in ('date','symbol','side','quantity','price','value','fee'):
        assert [t[key] for t in before]==[t[key] for t in after],key

    code='''import numpy as np
import pandas as pd
from qlib.strategy.base import BaseStrategy
from qlib.backtest.decision import TradeDecisionWO
class Strategy(BaseStrategy):
    def __init__(self):
        self.stock='SH601857'
        self.signal_log=[]
        super().__init__()
    def generate_trade_decision(self,execute_result=None):
        start,_=self.trade_calendar.get_step_time(self.trade_calendar.get_trade_step())
        self.signal_log.append({'trade_date':pd.Timestamp(start),'signal_date':pd.Timestamp(start)-pd.Timedelta(days=1),
            'signal':'hold','number':np.int64(3),'missing':np.nan})
        return TradeDecisionWO([],self)
'''
    source=AUDIT/'timestamp_strategy.py';atomic_text(source,code)
    settings=normalize(dict(strategy_branch='free',database_id='bigquant',provider=database('bigquant')['provider'],
        code=code,name='工程验收-日期日志',start='2018-01-01',end='2018-01-12',cash=100000.,benchmark='SH000852'))
    settings.pop('code');execute(settings,source,AUDIT/'timestamp_export')
    detail=result_detail(AUDIT/'timestamp_export')
    assert len(detail['settlements'])==9
    assert detail['settlements'][0]['signal']['number']==3
    assert detail['settlements'][0]['signal']['missing'] is None
    return {'legacy_rsi_replay_same_stock':True,'identical_trades':len(after),
            'identical_net_return':replay['net_return'],'timestamp_export_complete':True}


if __name__=='__main__':
    result={'http':verify_http(),'engine':verify_engine()}
    atomic_json(AUDIT/'acceptance.json',result)
    print(json.dumps(result,ensure_ascii=False,indent=2))
