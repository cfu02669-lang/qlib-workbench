"""Standalone strategy library, validated run settings, and result read models."""
from pathlib import Path
import ast,json,uuid,datetime,hashlib,math,re
from storage import atomic_json,atomic_text,read_object,note_issue,clear_issue
ROOT=Path(__file__).resolve().parent.parent
LIB=ROOT/'user_strategies'


def validate_code(code):
    if not isinstance(code,str) or not code.strip() or len(code.encode('utf-8'))>150000:raise ValueError('策略代码须为1至150000字节')
    tree=ast.parse(code)
    if not any(isinstance(x,ast.ClassDef) and x.name in ('Strategy','DualMAStrategy') for x in tree.body):raise ValueError('策略须定义Qlib Strategy或DualMAStrategy入口类；策略参数在代码中设置')
    compile(tree,'strategy.py','exec')
    return code


def classic_template(sid):
    names={'ma5_20':('双均线 MA5/MA20','dual_ma.py','ma')}
    if sid not in names:raise ValueError('未知经典策略')
    name,file,kind=names[sid]
    return {'id':sid,'name':name,'code':(ROOT/'strategies'/file).read_text(encoding='utf-8-sig'),
            'builtin':True,'strategy_kind':kind}


def strategies():
    result=[{'id':'ma5_20','name':'双均线 MA5/MA20','code':(ROOT/'strategies/dual_ma.py').read_text(encoding='utf-8-sig'),'builtin':True}]
    minute=ROOT/'strategies/daily_ma_minute.py'
    if minute.exists() and (ROOT/'data/cn_1min_history/source.json').exists():result.append({'id':'daily_ma_minute','name':'日均线信号 · 分钟撮合 MA5/MA20','code':minute.read_text(encoding='utf-8-sig'),'builtin':True,'default_freq':'1min'})
    if LIB.exists():
        for meta in sorted(LIB.glob('*.json')):
            try:
                item=read_object(meta)
                if item.get('archived'):continue
                if not re.fullmatch('[a-z0-9_]{1,48}',item['id']) or meta.stem!=item['id']:raise ValueError('策略元数据ID不匹配')
                source=LIB/(item['id']+'.py')
                code=item.get('code') if item.get('schema_version')==2 else source.read_text(encoding='utf-8-sig')
                validate_code(code)
                if item.get('sha256') and hashlib.sha256(code.encode()).hexdigest()!=item['sha256']:raise ValueError('策略源码哈希与元数据不匹配')
                item['code']=code;item['builtin']=False
                result=[x for x in result if x['id']!=item['id']];result.append(item)
            except (OSError,ValueError,TypeError,KeyError,SyntaxError) as error:
                note_issue(meta,error)
    return result


def save_strategy(v):
    code=validate_code(v['code']);name=str(v.get('name','新策略')).strip()
    if not name or len(name)>60:raise ValueError('策略名称应为1至60个字符')
    sid=v.get('id') or uuid.uuid4().hex[:16]
    if not re.fullmatch('[a-z0-9_]{1,48}',sid):raise ValueError('策略ID无效')
    LIB.mkdir(exist_ok=True)
    if sid in ('ma5_20','daily_ma_minute','rsi_wilder'):sid=uuid.uuid4().hex[:16]
    source=LIB/(sid+'.py')
    # Keep revisions rather than overwriting the only copy.
    if source.exists():
        revisions=LIB/'revisions';revisions.mkdir(exist_ok=True)
        previous=source.read_text(encoding='utf-8-sig')
        metadata=LIB/(sid+'.json')
        if metadata.exists():
            old=read_object(metadata)
            previous=old.get('code',previous)
            if old.get('schema_version')!=2:
                old.update(schema_version=2,code=previous)
                atomic_json(metadata,old)
        atomic_text(revisions/(sid+'_'+datetime.datetime.now().strftime('%Y%m%d%H%M%S%f')+'.py'),previous)
    atomic_text(source,code)
    item={'id':sid,'name':name,'updated':datetime.datetime.now().isoformat(),'sha256':hashlib.sha256(code.encode()).hexdigest(),
          'schema_version':2,'code':code}
    atomic_json(LIB/(sid+'.json'),item)
    return {**item,'code':code,'builtin':False}


def archive_strategy(sid):
    if sid in ['ma5_20','daily_ma_minute','rsi_wilder']:raise ValueError('内置模板不能归档；可另存为新策略')
    if not re.fullmatch('[a-z0-9_]{1,48}',sid):raise ValueError('策略ID无效')
    p=LIB/(sid+'.json');item=read_object(p);item['archived']=True
    atomic_json(p,item);return {'ok':True}


def normalize(v):
    p=dict(v)
    mode=p.get('universe_mode','code' if p.get('strategy_branch')=='free' else 'single')
    if mode not in ('single','all','code'):raise ValueError('回测范围须为单标的或全市场')
    if mode=='code' and p.get('strategy_branch')!='free':raise ValueError('代码股票池仅供旧自由代码快照使用')
    chosen_stock=(p.get('single_stock') or p.get('stock','SZ000001')) if mode=='single' else 'SZ000001'
    if mode=='all' and chosen_stock=='ALL':chosen_stock='SZ000001'
    p['universe_mode']=mode
    raw=p.get('max_positions',5)
    if isinstance(raw,bool) or not float(raw).is_integer() or not 1<=float(raw)<=1000:raise ValueError('最大持仓数须为1至1000的整数')
    p['max_positions']=int(raw);p['max_weight']=float(p.get('max_weight',.2))
    if not math.isfinite(p['max_weight']) or not 0<p['max_weight']<=1:raise ValueError('单股预算比例须在0至1之间')
    # Only explicit new free-code requests opt in; old CLI requests stay compatible.
    from code_strategy import FORM_FIELDS
    code_driven=p.get('strategy_branch')=='free'
    if code_driven:
        for key in FORM_FIELDS:p.pop(key,None)
    p['configuration_mode']='code' if code_driven else 'form'
    p['strategy_branch']=p.get('strategy_branch','free')
    if p['strategy_branch'] not in ('classic','free'):raise ValueError('未知固定策略分支')
    if p['strategy_branch']=='classic':
        template=classic_template(p.get('strategy_id','ma5_20'))
        if p.get('code') and p['code']!=template['code']:raise ValueError('经典策略代码不可改写，请使用自由代码策略回测')
        p.update(code=template['code'],name=template['name'],strategy_kind=template['strategy_kind'],strategy_id=template['id'])
    p['code']=validate_code(p['code'])
    rsi_file=ROOT/'strategies/rsi_wilder.py'
    is_rsi=rsi_file.exists() and p['code']==rsi_file.read_text(encoding='utf-8-sig')
    if is_rsi and not code_driven:p['strategy_kind']='rsi'

    p['name']=str(p.get('name','双均线')).strip()[:60]
    p['stock']=str(chosen_stock).strip().upper()
    if not re.fullmatch('(SH|SZ|BJ)[0-9]{6}',p['stock']):raise ValueError('股票代码格式应为SZ000001、SH600000等')
    for field,default in [('short_window',5),('long_window',20)]:p[field]=int(p.get(field,default))
    if not 1<=p['short_window']<p['long_window']<=500:raise ValueError('均线窗口须为1≤短线<长线≤500')
    for field,default in [('cash',1000000),('risk',1.0 if is_rsi else .95),('open_cost',.0005),('close_cost',.0015),('min_cost',5),('limit_threshold',.095)]:
        p[field]=float(p.get(field,default))
        if not math.isfinite(p[field]):raise ValueError('参数必须为有限数值')
    if not 0<p['cash']<=1e12 or not 0<p['risk']<=1:raise ValueError('资金或仓位比例无效')
    if any(not 0<=p[k]<.2 for k in ['open_cost','close_cost']) or not 0<=p['min_cost']<=10000 or not 0<p['limit_threshold']<1:raise ValueError('费用或涨跌停阈值无效')
    p['freq']=p.get('freq','day')
    if p['freq'] not in ['day','1min','5min']:raise ValueError('执行周期须为day、1min或5min')
    p['volume_participation']=float(p.get('volume_participation',.1))
    if not .001<=p['volume_participation']<=1:raise ValueError('分钟成交量参与率须为0.001至1')
    p['start']=datetime.date.fromisoformat(p.get('start','2025-01-01')).isoformat();p['end']=datetime.date.fromisoformat(p.get('end','2025-12-31')).isoformat()
    if p['start']>p['end'] or (p['start']==p['end'] and p['freq']=='day'):raise ValueError('开始日期须早于结束日期')
    from data_access import active_provider,validate_reference_range
    provider=Path(p.get('provider') or active_provider());provider=(ROOT/provider).resolve() if not provider.is_absolute() else provider.resolve()
    if not provider.is_relative_to(ROOT.parents[1].resolve()):raise ValueError('数据目录须位于工作区内')
    if p.get('database_id'):
        from subdatabases import database
        chosen=database(p['database_id'])
        if provider!=Path(chosen['provider']).resolve():raise ValueError('回测界面与数据目录不匹配，请使用该界面的固定数据库')
    marker=provider/'source.json'
    if marker.exists():
        metadata=json.loads(marker.read_text(encoding='utf-8'))
        if metadata.get('database_id'):p['database_id']=metadata['database_id']
    cal=provider/'calendars/day.txt'
    if not cal.exists() or (provider/'IMPORTING').exists():raise ValueError('日线数据不存在或导入未完成')
    dates=cal.read_text().splitlines()
    if p['start']<dates[0] or p['end']>dates[-1]:raise ValueError(f'日期超出数据范围 {dates[0]} 至 {dates[-1]}')
    if p['end']>=dates[-1]:raise ValueError('日频回测需要下一交易日日历，请将结束日期设在最后交易日之前')
    if p['freq']!='day':
        from data_access import source_status
        if not (provider/('calendars/'+p['freq']+'.txt')).exists() or source_status(provider).get('status')!='ready':raise ValueError('分钟撮合需要已接入的历史分钟数据源及对应日历')
        if p['code']==(ROOT/'strategies/dual_ma.py').read_text(encoding='utf-8-sig'):raise ValueError('请选择“日均线信号 · 分钟撮合”模板；原日线模板仅支持日频')
    p['provider']=str(provider);p['benchmark']=str(p.get('benchmark','SH000852')).strip().upper()
    if p['benchmark'] and not re.fullmatch('(SH|SZ|BJ)[0-9]{6}',p['benchmark']):raise ValueError('基准代码格式无效')
    validate_reference_range(provider,p['end'],benchmark=p['benchmark'],start=p['start'])
    p['deal_price']=p.get('deal_price','open')
    if p['deal_price'] not in ['open','close','vwap']:raise ValueError('成交价格字段无效')
    if is_rsi and not code_driven:
        if p['freq']!='day' or p['deal_price']!='open':raise ValueError('原RSI策略仅支持日线信号、下一交易日开盘成交')
        raw=p.get('rsi_window',14)
        if isinstance(raw,bool) or float(raw)!=int(raw) or int(raw)<2:raise ValueError('RSI窗口须为大于等于2的整数')
        p['rsi_window']=int(raw)
        p['rsi_oversold']=float(p.get('rsi_oversold',30));p['rsi_overbought']=float(p.get('rsi_overbought',70))
        if not 0<p['rsi_oversold']<50<p['rsi_overbought']<100:raise ValueError('RSI须满足0<超卖线<50<超买线<100')
        p['rsi_exit_rule']=p.get('rsi_exit_rule','overbought')
        if p['rsi_exit_rule'] not in ('overbought','midline'):raise ValueError('未知RSI退出规则')
        raw=p.get('rsi_warmup_sessions',p['rsi_window']+1)
        if isinstance(raw,bool) or float(raw)!=int(raw) or (not p.get('rsi_history_start') and int(raw)<p['rsi_window']+1):raise ValueError('RSI预热须至少window+1个交易日')
        p['rsi_warmup_sessions']=int(raw)
        if p.get('rsi_history_start'):
            p['rsi_history_start']=datetime.date.fromisoformat(p['rsi_history_start']).isoformat()
            if p['rsi_history_start']>=p['start']:raise ValueError('RSI历史起点须早于研究开始日')
    if code_driven:
        for key in FORM_FIELDS:p.pop(key,None)
        if mode=='single':p['stock']=str(chosen_stock).strip().upper()
    if mode=='all' and p['freq']!='day':raise ValueError('全市场组合模式目前支持日线')
    return p



def result_detail(folder):
    import pandas as pd,numpy as np
    from settlement import performance,narrate_day
    summary=json.loads((folder/'summary.json').read_text(encoding='utf-8'))
    report=pd.read_csv(folder/'report.csv',index_col=0,parse_dates=True);report.index.name='datetime'
    settings=summary.get('settings',{});cash=float(settings.get('cash',1000000))
    statements_file=folder/'settlements.json'
    complete=statements_file.exists()
    statements=json.loads(statements_file.read_text(encoding='utf-8')) if complete else []
    trades=json.loads((folder/'trades.json').read_text(encoding='utf-8')) if (folder/'trades.json').exists() else []
    signals=pd.read_csv(folder/'signals.csv').replace([np.inf,-np.inf],np.nan) if (folder/'signals.csv').exists() else pd.DataFrame()
    if not complete:
        previous=cash;previous_cash=cash;previous_cost=0.
        legacy_positions={}
        if (folder/'positions.pkl').exists():
            legacy_positions={pd.Timestamp(k).strftime('%Y-%m-%d'):pos for k,pos in pd.read_pickle(folder/'positions.pkl').items()}
        for timestamp,row in report.iterrows():
            day=pd.Timestamp(timestamp).strftime('%Y-%m-%d');fee=float(row['total_cost'])-previous_cost
            original_position=legacy_positions.get(day);holdings=[]
            if original_position is not None:
                for symbol in original_position.get_stock_list():
                    qty=float(original_position.get_stock_amount(symbol));price=float(original_position.get_stock_price(symbol))
                    holdings.append({'symbol':symbol,'adjusted_qty':qty,'adjusted_price':price,'market_value':qty*price,'cost_basis':None,'unrealized_pnl':None})
            statements.append({'date':day,'opening_equity':previous,'closing_equity':float(row['account']),
              'opening_cash':previous_cash,'closing_cash':float(row['cash']),'market_value':float(row['value']),
              'daily_pnl':float(row['account'])-previous,'daily_return':float(row['return']-row['cost']),
              'fees':fee,'buy_value':None,'sell_value':None,'realized_pnl':None,'unrealized_pnl':None,
              'trades':[],'holdings':holdings,'source':'legacy_daily_report','complete':False,
              'explanation':'旧回测只保存每日账户报表，没有逐笔成交回报；本页展示原始日结，不推算成交数量和已实现盈亏。重新运行可生成完整交割单。'})
            previous=float(row['account']);previous_cash=float(row['cash']);previous_cost=float(row['total_cost'])
    for statement in statements:statement['accounting_explanation']=narrate_day(statement)
    quote=pd.read_csv(folder/'quotes.csv') if (folder/'quotes.csv').exists() else pd.DataFrame()
    perf=summary.get('performance') or performance(report,cash,trades if complete else None)
    execution_text=('全市场组合：一份总资金共享，逐日历史股票池；逐股独立策略状态，组合持仓与单股预算受约束。股票池见universe.json，不展示单一股票K线作为组合图。' if summary.get('universe_mode')=='all' else '单股或原代码股票池：标的与参数见本次代码和settings，信号时序以核验结果为准。')
    execution_text+=('BigQuant采用逐日个股真实限价及退市终值保护。' if summary.get('database_id')=='bigquant' else '其他数据源沿用其已保存的执行与统一阈值假设。')
    execution_text+='K线撮合不包含逐笔排队，本交割单为回测产物，不是券商交割单。'
    def records(frame):return json.loads(frame.reset_index().to_json(orient='records',date_format='iso'))
    return {'summary':summary,'performance':perf,'report':records(report),'signals':records(signals),
            'quotes':records(quote),'settlements':statements,'trades':trades,'complete':complete,
            'code':(folder/'strategy.py').read_text(encoding='utf-8-sig') if (folder/'strategy.py').exists() else None,
            'definitions':{'quantities':'quantity为按Qlib成交因子换算的原始股数；adjusted_qty为复权单位。原始成交价=复权成交价/factor。',
              'fees':'fee为Qlib交易引擎返回的总交易费用，当前配置未分项记录佣金/印花税，不能据此拆分。',
              'pnl':'每日盈亏=日末总资产−日初总资产。已实现盈亏用加权平均成本法，含已分摊买入费用和卖出费用。',
              'performance':'年化按252交易日，无风险利率设为0；Alpha为日收益对基准回归截距×252，Beta为协方差/方差；缺少样本或无波动时显示—。卖出胜率按有实际成交的卖出笔数计算，平均持仓按完整平仓周期的交易日数计算。',
              'execution':execution_text}}


def daily_csv(folder,date):
    import csv,io
    detail=result_detail(folder)
    day=next((x for x in detail['settlements'] if x['date']==date),None)
    if day is None:raise ValueError('该日期没有交易日记录')
    out=io.StringIO();writer=csv.writer(out)
    writer.writerow(['记录类型','交易日期/时间','项目/股票代码','方向','数值/数量','单价','成交金额','交易费用','资金变动','说明'])
    fields=[('日初总资产','opening_equity'),('日末总资产','closing_equity'),('日初现金','opening_cash'),('日末现金','closing_cash'),('日末持仓市值','market_value'),('当日盈亏','daily_pnl'),('交易费用合计','fees'),('买入金额','buy_value'),('卖出金额','sell_value'),('已实现盈亏','realized_pnl'),('未实现盈亏','unrealized_pnl')]
    for label,key in fields:writer.writerow(['账户日结',date,label,'',day.get(key),'','','','',''])
    writer.writerow(['交割说明',date,'','','','','','','',day['explanation']+' '+day.get('accounting_explanation','')])
    for t in day['trades']:writer.writerow(['实际模拟成交',t.get('time',date),t['symbol'],'买入' if t['side']=='buy' else '卖出',t['quantity'],t['price'],t['value'],t['fee'],t['cash_change'],t['reason']])
    for h in day['holdings']:writer.writerow(['日末持仓(复权单位)',date,h['symbol'],'',h['adjusted_qty'],h['adjusted_price'],h['market_value'],'','','成本及未实现盈亏见页面明细'])
    writer.writerow(['口径说明',date,'','','','','','','',detail['definitions']['fees']+' '+detail['definitions']['execution']])
    return out.getvalue().encode('utf-8-sig')

