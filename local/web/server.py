"""Local Qlib workbench. Bind to loopback only; all execution happens in isolated jobs."""
import os,sys,json,threading,datetime,copy,csv,io,math,re
from pathlib import Path
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
WORKSPACE=ROOT.parents[1]
WEB=ROOT/'web'; JOBS=ROOT/'jobs'; JOBS.mkdir(exist_ok=True)
os.chdir(ROOT)
import yaml
from data_access import source_status
from subdatabases import databases
from storage import atomic_json,atomic_text,read_object,note_issue,clear_issue,diagnostics,json_value
from job_manager import recover_jobs,job_state
from runtime_identity import runtime_identity
from job_config import inside, config, validate, build, resolve_run
from workbench_api import Workbench, GUI_KINDS, describe
LOCK=threading.Lock()

def read(p): return read_object(p)
def write(p,v): atomic_json(p,v)
def launch(kind,payload):
    with LOCK:
        return Workbench(JOBS).submit(kind,payload,_gui=True)


def jobs():
    return sorted([job_state(f.parent) for f in JOBS.glob('*/job.json')],
                  key=lambda m:m.get('created',''),reverse=True)

def runpath(rid): return resolve_run(rid,ROOT)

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
            if path=='/api/state':return self.respond({'runtime':runtime_identity(),'config':config(),'jobs':jobs(),'runs':runs(),'guide':(ROOT/'使用说明.md').read_text(encoding='utf-8')+'\n\n'+(WEB/'README.md').read_text(encoding='utf-8')+'\n\n'+(ROOT/'机器学习模型使用说明.md').read_text(encoding='utf-8')+'\n\n'+(ROOT/'币安连接使用说明.md').read_text(encoding='utf-8'),'workspace':str(WORKSPACE),'databases':databases(),'data_source':source_status(config()['qlib_init']['provider_uri']),'ml_models':__import__('ml_registry').catalog(),'ml_configs':__import__('ml_registry').profiles(config()),'data_safety':__import__('data_access').bigquant_safety_status(next((d['provider'] for d in databases() if d['id']=='bigquant'),None)),'warnings':diagnostics()})
            if path=='/api/strategy-validation-export':
                ident=q.get('id',[''])[0];name=q.get('name',[''])[0]
                files={'result.json','net_returns.csv','ohlc.csv','trades.csv','wfo_curves.npz','bar_permutation/manifest.json',
                       'trades.csv.opt_surface.csv','trades.csv.opt_surface.parquet','baseline_reconciliation.json'}
                native=re.fullmatch(r'fee_x[123]/(?:report\.csv|summary\.json)',name)
                if not re.fullmatch(r'[0-9a-f]{12}',ident) or (name not in files and not native):
                    raise ValueError('无效验证导出参数')
                folder=JOBS/ident
                if job_state(folder).get('kind')!='strategy_validation' or not (folder/'result.json').is_file():
                    raise ValueError('策略验证尚未完成')
                return self.respond((folder/name).read_bytes(),content='application/octet-stream')
            if path=='/api/binance-backtest-export':
                ident=q.get('id',[''])[0];name=q.get('name',[''])[0]
                if not ident.isalnum() or name not in ('report.csv','trades.csv','funding.csv','signals.csv','daily.csv','summary.json','strategy.py'):
                    raise ValueError('无效合约回测导出参数')
                folder=ROOT/'results/binance_usdm'/ident
                if not (folder/'summary.json').is_file():raise ValueError('合约回测尚未完成')
                return self.respond((folder/name).read_bytes(),content='application/json; charset=utf-8' if name.endswith('.json') else 'text/plain; charset=utf-8' if name.endswith('.py') else 'text/csv; charset=utf-8')
            if path=='/api/task-schema':
                return self.respond(describe(q.get('kind',[''])[0]))
            if path=='/api/research-artifact':
                name=q.get('name',[''])[0]
                if name not in {'factor_rank_ic.csv','walk_forward_ic.csv','risk_weights.csv'}:
                    raise ValueError('无效研究工件名称')
                service=Workbench(JOBS)
                record=service.receipt(q.get('id',[''])[0])
                if record['job']['kind']!='research_review' or record['job']['status']!='success' or name not in (record['result'] or {}).get('artifacts',[]):
                    raise ValueError('研究工件不可下载')
                folder=Path(record['directory'])
                artifact=(folder/name).resolve()
                if artifact.parent!=folder:raise ValueError('无效研究工件路径')
                return self.respond(artifact.read_bytes(),content='text/csv; charset=utf-8')
            if path=='/api/job-receipt':
                return self.respond(Workbench(JOBS).receipt(q.get('id',[''])[0],events=True))
            if path=='/api/experiment-events':
                ident=q.get('id',[''])[0]
                if not re.fullmatch(r'[0-9a-f]{12}',ident):raise ValueError('无效任务ID')
                from experiment_tracker import ExperimentTracker
                return self.respond({'run_id':ident,'events':ExperimentTracker().events(ident)})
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
            if path in ['/chart_interaction.js','/chart_workbench.js','/ml.js','/binance.js','/binance_backtest.js','/binance_online.js','/binance_strategy.js','/strategy_validation.js','/research_review.js']:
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
            if path.startswith('/api/binance/'):
                if path=='/api/binance/strategy-templates':
                    from binance_strategy import templates
                    return self.respond(templates())
                if path=='/api/binance/snapshots':
                    from binance_history import snapshots
                    return self.respond(snapshots())
                if path=='/api/binance/online':
                    from binance_online import sessions
                    return self.respond(sessions(v))
                if path=='/api/binance/backtests':
                    from binance_futures_backtest import results
                    return self.respond(results(v))
                from binance_gateway import dispatch
                return self.respond(dispatch(path.removeprefix('/api/binance/'),v))
            if path=='/api/research-preflight':
                return self.respond(Workbench(JOBS).preflight('research_review',v))
            if path=='/api/job':
                assert v['kind'] in GUI_KINDS;return self.respond(launch(v['kind'],v.get('params',{})))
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
                with LOCK:Workbench(JOBS).cancel(jid)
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
    from packaging.version import Version
    identity = runtime_identity()
    if not identity['isolated'] or Version(identity['mlflow']) < Version('3.18.1'):
        raise SystemExit('Use the isolated environment created by local/install.py with MLflow >= 3.18.1')
    if not identity['checkout_runtime']:
        raise SystemExit('Run local/install.py or use the project virtual environment before starting the workbench')
    print(f'Qlib Workbench: http://127.0.0.1:{args.port}',flush=True)
    recover_jobs(JOBS)
    ThreadingHTTPServer(('127.0.0.1',args.port),Handler).serve_forever()

