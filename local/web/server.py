"""Local Qlib workbench. Bind to loopback only; all execution happens in isolated jobs."""
import os,sys,json,uuid,threading,subprocess,datetime,copy,csv,io,math,re
from pathlib import Path
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
WORKSPACE=ROOT.parents[1]
WEB=ROOT/'web'; JOBS=ROOT/'jobs'; JOBS.mkdir(exist_ok=True)
os.chdir(ROOT)
import yaml
from data_access import init_kwargs,source_status,validate_reference_range
from subdatabases import databases
from storage import atomic_json,atomic_text,read_object,note_issue,clear_issue,diagnostics,json_value
from job_manager import submission_lock,recover_jobs,job_state,update_job,cancel_job
LOCK=threading.Lock(); PROCESSES={}

def read(p): return read_object(p)
def write(p,v): atomic_json(p,v)
def inside(p,base=WORKSPACE):
    p=Path(p);p=(ROOT/p).resolve() if not p.is_absolute() else p.resolve()
    if not p.is_relative_to(base.resolve()): raise ValueError('路径必须位于工作区内')
    return p
def config():return yaml.safe_load((ROOT/'workflow.yaml').read_text(encoding='utf-8'))
def validate(c):
    if c.get('ml_model_id'):
        from ml_registry import validate_model_config
        validate_model_config(c)
    elif c['task']['model']['class']!='LGBModel' or c['task']['dataset']['kwargs']['handler']['class']!='Alpha158':raise ValueError('未知机器学习配置')
    seg=c['task']['dataset']['kwargs']['segments']; pairs=[]
    for k in ['train','valid','test']:
        a,b=map(datetime.date.fromisoformat,seg[k]);assert a<b,'日期起止顺序错误';pairs.append((a,b))
    assert pairs[0][1]<pairs[1][0] and pairs[1][1]<pairs[2][0],'训练、验证、测试不得重叠'
    p=inside(c['qlib_init']['provider_uri']); assert not (p/'IMPORTING').exists(),'数据集导入尚未完成'; assert (p/'calendars/day.txt').exists(),'请选择含day.txt的日线数据集；分钟数据不能运行此日线模板'
    s=c['port_analysis_config']['strategy']['kwargs'];b=c['port_analysis_config']['backtest'];m=c['task']['model']['kwargs']
    assert 1<=int(s['topk'])<=1000 and 0<=int(s['n_drop'])<=int(s['topk']),'持仓或换仓数量无效'
    assert 0<float(b['account'])<=1e12,'资金范围无效'
    if not c.get('ml_model_id'):assert 1<=int(m['num_boost_round'])<=2000 and 1<=int(m['num_threads'])<=16,'训练轮数或线程数超出限制'
    for k in ['open_cost','close_cost']:assert 0<=float(b['exchange_kwargs'][k])<0.2,'费率须在0到0.2之间'
    assert 0<=float(b['exchange_kwargs']['min_cost'])<=10000,'最低费用无效'
    assert 0<float(b['exchange_kwargs']['limit_threshold'])<1,'涨跌停阈值无效'
    assert b['exchange_kwargs']['deal_price'] in ['open','close','vwap'],'成交价格字段无效'
    dates=(p/'calendars/day.txt').read_text().splitlines()
    assert str(pairs[0][0])>=dates[0] and str(pairs[-1][1])<=dates[-1],'实验日期超出数据日历范围'
    # Membership and benchmark admission applies to every requested segment.
    ranges=c.get('ml_segments',seg)
    for name,dates in ranges.items():
        try:validate_reference_range(c['qlib_init']['provider_uri'],dates[1],c['market'],c['benchmark'],start=dates[0])
        except ValueError as error:raise ValueError(name+'区间：'+str(error)) from error
    holdout=c.get('ml_evaluation',{}).get('holdout')
    if holdout:
        try:validate_reference_range(c['qlib_init']['provider_uri'],holdout[1],c['market'],c['benchmark'],start=holdout[0])
        except ValueError as error:raise ValueError('最终留出区间：'+str(error)) from error
    return c

def build(v):
    if v.get('model_id'):
        from ml_registry import build_config
        return validate(build_config(config(),v))
    c=config();h=c['task']['dataset']['kwargs']['handler']['kwargs']; seg=c['task']['dataset']['kwargs']['segments'];b=c['port_analysis_config']['backtest'];s=c['port_analysis_config']['strategy']['kwargs'];m=c['task']['model']['kwargs']
    for k in ['provider_uri']: c['qlib_init'][k]=v.get(k,c['qlib_init'][k])
    for k in ['market','benchmark']:c[k]=v.get(k,c[k])
    h['instruments']=c['market'];b['benchmark']=c['benchmark']
    for k in ['train','valid','test']:seg[k]=v.get(k,seg[k])
    h.update(start_time=seg['train'][0],end_time=seg['test'][1],fit_start_time=seg['train'][0],fit_end_time=seg['train'][1])
    b.update(start_time=seg['test'][0],end_time=seg['test'][1])
    for k in ['topk','n_drop']:s[k]=int(v.get(k,s[k]))
    b['account']=float(v.get('account',b['account']))
    for k in ['open_cost','close_cost','min_cost','limit_threshold']:b['exchange_kwargs'][k]=float(v.get(k,b['exchange_kwargs'][k]))
    b['exchange_kwargs']['deal_price']=v.get('deal_price',b['exchange_kwargs']['deal_price'])
    for k in ['num_boost_round','num_threads','num_leaves','max_depth']:m[k]=int(v.get(k,m[k]))
    m['learning_rate']=float(v.get('learning_rate',m['learning_rate']))
    # Recreate aliases explicitly, including configs loaded without shared anchors.
    c['task']['record'][-1]['kwargs']['config']=c['port_analysis_config']
    c['qlib_init'].pop('feature_provider',None)
    c['qlib_init'].update(init_kwargs(c['qlib_init']['provider_uri']))
    return validate(c)

def launch(kind,payload):
    with LOCK,submission_lock(JOBS):
        if kind=='independent':
            from independent import normalize
            payload=normalize(payload)
        # Validate before creating persistent task metadata.
        prepared=build(payload) if kind in ['check','backtest','stress','rolling'] else None
        if kind in ('stress','rolling') and prepared.get('ml_evaluation',{}).get('stage')=='final_holdout':
            raise ValueError('最终留出验收只运行一次；滚动和成本调试请使用开发阶段')
        jid=uuid.uuid4().hex[:12];d=JOBS/jid;d.mkdir()
        if kind=='independent':atomic_text(d/'strategy.py',payload['code'])
        if prepared is not None:atomic_text(d/'workflow.yaml',yaml.safe_dump(prepared,allow_unicode=True,sort_keys=False))
        write(d/'request.json',payload)
        meta={'id':jid,'kind':kind,'database_id':payload.get('database_id'),'model_id':prepared.get('ml_model_id') if prepared else None,'status':'running',
              'spawn_pending':True,'created':datetime.datetime.now().isoformat(timespec='seconds')}
        write(d/'job.json',meta)
        log=(d/'log.txt').open('wb');env=os.environ.copy()
        env.update(PYTHONUTF8='1',PYTHONUNBUFFERED='1',MLFLOW_ALLOW_FILE_STORE='true',MLFLOW_DISABLE_AGENT_HINT='1')
        try:
            p=subprocess.Popen([sys.executable,str(WEB/'worker.py'),kind,str(d)],cwd=ROOT,env=env,
                stdout=log,stderr=subprocess.STDOUT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        except Exception as error:
            log.close();update_job(d,status='failed',spawn_pending=False,error=str(error),exit_code=1)
            raise
        PROCESSES[jid]=p
        import psutil
        try:update_job(d,pid=p.pid,process_created=psutil.Process(p.pid).create_time(),spawn_pending=False)
        except psutil.NoSuchProcess:pass  # The worker may already have published its result.
        def finish():
            code=p.wait();log.close()
            with LOCK:
                try:
                    update_job(d,status='success' if code==0 else 'failed',exit_code=code,spawn_pending=False)
                finally:PROCESSES.pop(jid,None)
        threading.Thread(target=finish,daemon=True).start()
        return read(d/'job.json')


def jobs():
    return sorted([job_state(f.parent) for f in JOBS.glob('*/job.json')],
                  key=lambda m:m.get('created',''),reverse=True)

def runpath(rid):
    if rid.startswith('local:'):
        name=rid.removeprefix('local:')
        if not re.fullmatch(r'dual_ma_[0-9]{8}_[0-9]{6}_[0-9]{6}',name):raise ValueError('无效本地回测ID')
        base=(ROOT/'results').resolve()
        candidates=[base/name]+[base/db/name for db in ('legacy_three','bigquant','historical')]
        matches=[p for p in candidates if (p/'summary.json').is_file() and (p/'report.csv').is_file()]
        if len(matches)!=1:raise ValueError('本地回测不存在、尚未完成或ID冲突')
        return matches[0]
    if not rid.isalnum():raise ValueError('无效实验ID')
    found=list((ROOT/'mlruns').glob('*/'+rid+'/meta.yaml'))
    if not found:raise ValueError('实验不存在')
    return found[0].parent

def runs():
    out=[]
    for f in (ROOT/'mlruns').glob('*/*/meta.yaml'):
        try:
            m=yaml.safe_load(f.read_text(encoding='utf-8'));d=f.parent
            if not isinstance(m,dict):raise ValueError('实验元数据须为对象')
            started=m.get('start_time') or 0
            if not isinstance(started,(int,float)) or not math.isfinite(started):raise ValueError('实验开始时间无效')
            clear_issue(f)
            identity_files=list((d/'artifacts/workbench').glob('model_info_*.json'))
            identity=read(identity_files[0]) if identity_files else {}
            metrics={}
            for x in (d/'metrics').rglob('*'):
                if x.is_file():
                    try:value=float(x.read_text().splitlines()[-1].split()[1]);metrics[str(x.relative_to(d/'metrics'))]=value if math.isfinite(value) else None
                    except (ValueError,IndexError):pass
            out.append({'id':d.name,'label':identity.get('model_name','Qlib 实验'),'model_id':identity.get('model_id','lightgbm'),'feature_set':identity.get('feature_set','Alpha158'),'evaluation_stage':identity.get('evaluation',{}).get('stage','historical_unclassified'),'research_status':identity.get('research_admission',{}).get('status','historical_unclassified'),'execution_policy':identity.get('execution_policy',{}),'source':'mlflow','period':(identity['segments']['test'][0]+' — '+identity['segments']['test'][1]) if identity.get('segments') else '见机器学习配置','status':m.get('status'),'started':m.get('start_time'),'metrics':metrics,'artifacts':[str(x.relative_to(d/'artifacts')).replace('\\','/') for x in (d/'artifacts').rglob('*') if x.is_file()]})
        except (OSError,ValueError,TypeError,KeyError,AttributeError,yaml.YAMLError) as error:
            note_issue(f,error)
            continue
    # Discover standalone completed runs without copying or rerunning them.
    for f in list((ROOT/'results').glob('dual_ma_*/summary.json'))+[p for db in ('legacy_three','bigquant','historical') for p in (ROOT/'results'/db).glob('dual_ma_*/summary.json')]:
        d=f.parent
        if not re.fullmatch(r'dual_ma_[0-9]{8}_[0-9]{6}_[0-9]{6}',d.name) or not (d/'report.csv').is_file():continue
        try:
            m=read(f);settings=m.get('settings',{})
            stamp=datetime.datetime.strptime(d.name.removeprefix('dual_ma_'),'%Y%m%d_%H%M%S_%f').timestamp()*1000
            metrics={k:m[k] for k in ['days','golden_crosses','death_crosses','net_return','max_drawdown'] if isinstance(m.get(k),(int,float)) and math.isfinite(m[k])}
            risk=d/'risk.csv'
            if risk.exists():
                with risk.open(encoding='utf-8-sig',newline='') as stream:
                    for row in list(csv.reader(stream))[1:]:
                        if len(row)>1:
                            try:value=float(row[1])
                            except (ValueError,TypeError):continue
                            if math.isfinite(value):metrics['qlib_risk.'+row[0]]=value
            out.append({'id':'local:'+d.name,'label':((m.get('strategy_name') or '双均线') + ('' if f"MA{m.get('short_days',5)}/MA{m.get('long_days',20)}" in (m.get('strategy_name') or '') else ('' if m.get('strategy_kind','ma')!='ma' else f" MA{m.get('short_days',5)}/MA{m.get('long_days',20)}")) + f" · {m.get('stock','')}"),
                        'source':'local','universe_mode':m.get('universe_mode','code' if settings.get('configuration_mode')=='code' else 'single'),'universe_count':m.get('universe_count',len(m.get('codes',[])) or 1),'strategy_branch':m.get('strategy_branch',settings.get('strategy_branch','free')),'strategy_kind':m.get('strategy_kind','ma'),'database_id':m.get('database_id',settings.get('database_id','historical')),'database_name':m.get('database_name','分库前历史数据'),'execution_frequency':m.get('execution_frequency','day'),'period':str(settings.get('start',''))+' — '+str(settings.get('end','')),
                        'status':3,'started':stamp,'metrics':metrics,
                        'artifacts':sorted(x.name for x in d.iterdir() if x.is_file())})
        except (OSError,ValueError,TypeError,KeyError,AttributeError) as error:
            note_issue(f,error)
            continue
    for result in out:
        if result.get('source')=='local' and result.get('universe_mode')=='all':result['label']=result['label'].replace(' · ALL','')+' · 全市场组合（'+str(result['universe_count'])+'只）'
        if result.get('source')=='local' and result.get('execution_frequency','day')!='day':result['label']+=' · '+result['execution_frequency']+'撮合'
    return sorted(out,key=lambda r:r['started'] or 0,reverse=True)

class Handler(BaseHTTPRequestHandler):
    def respond(self,v,status=200,content='application/json; charset=utf-8'):
        data=v if isinstance(v,bytes) else json.dumps(json_value(v),ensure_ascii=False,allow_nan=False).encode();self.send_response(status);self.send_header('Content-Type',content);self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.end_headers();self.wfile.write(data)
    def valid_host(self):
        return self.headers.get("Host", "").split(":")[0] in ["127.0.0.1", "localhost"]
    def do_GET(self):
        try:
            assert self.valid_host(),"无效Host"
            u=urlparse(self.path);q=parse_qs(u.query);path=u.path
            if path=='/api/state':return self.respond({'config':config(),'jobs':jobs(),'runs':runs(),'guide':(ROOT/'使用说明.md').read_text(encoding='utf-8')+'\n\n'+(WEB/'README.md').read_text(encoding='utf-8')+'\n\n'+(ROOT/'机器学习模型使用说明.md').read_text(encoding='utf-8'),'workspace':str(WORKSPACE),'databases':databases(),'data_source':source_status(config()['qlib_init']['provider_uri']),'ml_models':__import__('ml_registry').catalog(),'ml_configs':__import__('ml_registry').profiles(config()),'data_safety':__import__('data_access').bigquant_safety_status(next((d['provider'] for d in databases() if d['id']=='bigquant'),None)),'warnings':diagnostics()})
            if path=='/api/strategy-library':
                from independent import strategies
                return self.respond(strategies())
            if path=='/api/strategy-snapshot':
                from snapshots import load_snapshot
                if not q['id'][0].startswith('local:'):raise ValueError('仅支持独立回测快照')
                return self.respond(load_snapshot(runpath(q['id'][0]),q['id'][0]))
            if path=='/api/independent-detail':
                from independent import result_detail
                if not q['id'][0].startswith('local:'):raise ValueError('仅支持独立回测')
                return self.respond(result_detail(runpath(q['id'][0])))
            if path=='/api/minute-detail':
                import pandas as pd
                folder=runpath(q['id'][0]);day=datetime.date.fromisoformat(q['date'][0]).isoformat()
                report=folder/'minute_report.csv'
                if not report.exists():raise ValueError('此结果没有分钟执行记录')
                frame=pd.read_csv(report,index_col=0,parse_dates=True);frame=frame.loc[frame.index.strftime('%Y-%m-%d')==day];frame.index.name='datetime'
                quotes=pd.read_csv(folder/'minute_quotes.csv');quotes=quotes.loc[quotes['datetime'].str.startswith(day)];quotes=quotes.drop(columns=['instrument']).set_index('datetime');quotes.index=pd.to_datetime(quotes.index);quotes.columns=[c.lstrip('$') for c in quotes.columns]
                frame=frame.join(quotes)
                return self.respond({'date':day,'rows':json.loads(frame.reset_index().to_json(orient='records',date_format='iso'))})
            if path=='/api/settlement-export':
                from independent import daily_csv
                if not q['id'][0].startswith('local:'):raise ValueError('仅支持独立回测')
                return self.respond(daily_csv(runpath(q['id'][0]),q['date'][0]),content='text/csv; charset=utf-8')
            if path=='/api/files':
                p=inside(q.get('path',['.'])[0]);return self.respond({'path':str(p),'entries':[{'name':x.name,'path':str(x),'dir':x.is_dir(),'bytes':x.stat().st_size if x.is_file() else None} for x in sorted(p.iterdir(),key=lambda x:(not x.is_dir(),x.name))][:1000]})
            if path=='/api/log':
                jid=q['id'][0];assert jid.isalnum();d=JOBS/jid
                return self.respond({'job':job_state(d),'log':(d/'log.txt').read_text(encoding='utf-8',errors='replace')[-60000:],'result':read(d/'result.json') if (d/'result.json').exists() else None})
            if path=='/api/query-csv':
                jid=q['id'][0];assert jid.isalnum();return self.respond((JOBS/jid/'query.csv').read_bytes(),content='text/csv; charset=utf-8')
            if path=='/api/result':
                import pandas as pd,numpy as np
                rid=q['id'][0];d=runpath(rid);f=d/'report.csv' if rid.startswith('local:') else d/'artifacts/portfolio_analysis/report_normal_1day.pkl'
                if not f.exists():raise ValueError('该实验没有组合回测结果')
                df=pd.read_csv(f,index_col=0,parse_dates=True) if rid.startswith('local:') else pd.read_pickle(f)
                df.index.name='datetime'
                df=df.replace([np.inf,-np.inf],np.nan)
                if q.get('format')==['csv']:return self.respond(df.to_csv().encode('utf-8-sig'),content='text/csv; charset=utf-8')
                result={'columns':list(df.columns),'rows':json.loads(df.reset_index().to_json(orient='records',date_format='iso'))}
                return self.respond(result)
            if path=='/api/artifact':
                rid=q['id'][0];base=runpath(rid);d=base if rid.startswith('local:') else base/'artifacts';p=(d/q['name'][0]).resolve();assert p.is_relative_to(d.resolve()) and p.is_file();return self.respond(p.read_bytes(),content='application/octet-stream')
            if path=='/api/preview':
                p=inside(q['path'][0]);encoding=q.get('encoding',['utf-8-sig'])[0]
                with p.open(encoding=encoding,newline='') as f:
                    reader=csv.DictReader(f);rows=[]
                    for i,row in enumerate(reader):
                        rows.append(row)
                        if i>=19:break
                return self.respond({'columns':reader.fieldnames,'rows':rows})
            if path in ['/chart_interaction.js','/chart_workbench.js','/ml.js']:
                return self.respond((WEB/path.lstrip('/')).read_bytes(),content='text/javascript; charset=utf-8')
            if path in ['/','/app.js','/style.css','/independent.js','/ptrade.css']:
                name={'/':'index.html','/app.js':'app.js','/style.css':'style.css','/independent.js':'independent.js','/ptrade.css':'ptrade.css'}[path];mime={'/':'text/html; charset=utf-8','/app.js':'text/javascript; charset=utf-8','/style.css':'text/css; charset=utf-8','/independent.js':'text/javascript; charset=utf-8','/ptrade.css':'text/css; charset=utf-8'}[path];return self.respond((WEB/name).read_bytes(),content=mime)
            self.respond({'error':'未找到'},404)
        except Exception as e:self.respond({'error':str(e)},400)
    def do_POST(self):
        try:
            assert self.valid_host(),'无效Host'
            if self.headers.get('Origin') not in [None,'http://'+self.headers.get('Host','')]:raise ValueError('拒绝跨站请求')
            if self.headers.get('Content-Type','').split(';')[0]!='application/json':raise ValueError('需要JSON请求')
            size=int(self.headers.get('Content-Length',0));assert size<=200000
            v=json.loads(self.rfile.read(size));path=urlparse(self.path).path
            if path=='/api/job':
                assert v['kind'] in ['check','query','backtest','import','stress','rolling','independent'];return self.respond(launch(v['kind'],v.get('params',{})))
            if path=='/api/strategy-save':
                from independent import save_strategy
                with LOCK:return self.respond(save_strategy(v))
            if path=='/api/strategy-archive':
                from independent import archive_strategy
                with LOCK:return self.respond(archive_strategy(v['id']))
            if path=='/api/config':
                c=build(v)
                if v.get('model_id'):
                    from ml_registry import PROFILES
                    target=PROFILES/(c['ml_model_id']+'.yaml')
                else:target=ROOT/'workflow.yaml'
                atomic_text(target,yaml.safe_dump(c,allow_unicode=True,sort_keys=False))
                return self.respond({'ok':True,'model_id':c.get('ml_model_id')})
            if path=='/api/cancel':
                jid=str(v['id'])
                if not jid.isalnum():raise ValueError('任务ID无效')
                with LOCK:cancel_job(JOBS/jid)
                return self.respond({'ok':True})
            if path=='/api/paper':
                with LOCK:
                    f=ROOT/'paper.json';ledger=read(f) if f.exists() else {'initial_cash':1000000,'cash':1000000,'positions':{},'orders':[]}
                    symbol=str(v['symbol']).upper();assert symbol.isalnum() and len(symbol)<20
                    qty=int(v['qty']);price=float(v['price']);fee=float(v.get('fee',0));assert math.isfinite(price) and math.isfinite(fee) and qty>0 and qty%100==0 and 0<price<1e6 and fee>=0
                    pos=ledger['positions'].get(symbol,0)
                    if v['side']=='buy':assert ledger['cash']>=qty*price+fee,'可用资金不足';ledger['cash']-=qty*price+fee;pos+=qty
                    else:assert v['side']=='sell' and pos>=qty,'持仓不足';ledger['cash']+=qty*price-fee;pos-=qty
                    ledger['positions'][symbol]=pos;ledger['orders'].append({**v,'time':datetime.datetime.now().isoformat()});write(f,ledger)
                return self.respond(ledger)
            if path=='/api/paper-state':return self.respond(read(ROOT/'paper.json') if (ROOT/'paper.json').exists() else {'cash':1000000,'positions':{},'orders':[]})
            self.respond({'error':'未找到'},404)
        except Exception as e:self.respond({'error':str(e)},400)
    def log_message(self,*args):pass

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--port',type=int,default=8765);args=parser.parse_args()
    print(f'Qlib Workbench: http://127.0.0.1:{args.port}',flush=True)
    recover_jobs(JOBS)
    ThreadingHTTPServer(('127.0.0.1',args.port),Handler).serve_forever()

