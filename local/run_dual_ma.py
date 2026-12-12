"""Standalone Qlib backtest with real execution ledger; usable from CLI and web."""
import argparse,json,os,datetime,hashlib,importlib.util
from pathlib import Path
ROOT=Path(__file__).resolve().parent
os.chdir(ROOT)
os.environ['MLFLOW_ALLOW_FILE_STORE']='true'
os.environ['MLFLOW_DISABLE_AGENT_HINT']='1'


def execute(settings, strategy_file=None, output=None, *, fee_multiple=1):
    import qlib,pandas as pd
    from qlib.data import D
    from qlib.backtest import backtest
    from qlib.contrib.evaluate import risk_analysis
    from settlement import SettlementExecutor,build_settlements,performance
    from strategies.dual_ma import DualMAStrategy
    v=dict(settings);v.setdefault('benchmark','SH000852');freq=v.get('freq','day');minute=freq!='day'
    end=(pd.Timestamp(v['end'])+pd.Timedelta(days=1)-pd.Timedelta(seconds=1)) if minute else v['end']
    from data_access import init_kwargs,source_status,validate_reference_range
    data_source=source_status(v['provider'])
    if v.get('database_id') and v['database_id']!=data_source.get('database_id'):
        raise ValueError('回测数据库标识与行情目录不匹配')
    if data_source.get('database_id'):
        v['database_id']=data_source['database_id']

    if freq not in data_source.get('frequencies',[freq]):raise ValueError('当前行情库仅支持日线，分钟数据已停用')
    validate_reference_range(v['provider'],v['end'],benchmark=v.get('benchmark'),start=v['start'])
    qlib.init(**init_kwargs(v['provider']))
    calendar=pd.DatetimeIndex(D.calendar(freq='day'))
    if pd.Timestamp(v['start'])<calendar[0] or pd.Timestamp(v['end'])>calendar[-1]:raise ValueError('回测区间超出数据日历范围')
    if pd.Timestamp(v['end'])>=calendar[-1]:raise ValueError('Qlib日频回测需要下一交易日作为区间边界，请将结束日期设在数据最后交易日之前')
    if minute and len(D.calendar(start_time=v['start'],end_time=end,freq=freq))>20000:raise ValueError('单次分钟回测最多20000根全市场日历K线，请缩短区间')
    cls=DualMAStrategy;module=None
    if minute:
        from strategies.daily_ma_minute import DualMAStrategy as MinuteStrategy
        cls=MinuteStrategy
    if not strategy_file and v.get('strategy_id')=='rsi_wilder':
        strategy_file=str(ROOT/'strategies/rsi_wilder.py')
    if strategy_file:
        spec=importlib.util.spec_from_file_location('user_backtest_strategy',strategy_file);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    code_driven=v.get('configuration_mode')=='code'
    if code_driven:
        if module is None:raise ValueError('自由代码回测需要策略代码文件')
        from code_strategy import code_configuration,strategy_codes
        cls,strategy_kwargs,execution_settings,declared_codes=code_configuration(module,v)
        v.update(execution_settings)
    else:
        if module is not None:cls=module.DualMAStrategy
        strategy_kwargs=dict(stock=v['stock'],short_window=v['short_window'],long_window=v['long_window'],risk_degree=v['risk'])
        if getattr(cls,'ACCEPTS_RESEARCH_CONTEXT',False):
            strategy_kwargs.update(window=int(v.get('rsi_window',14)),oversold=float(v.get('rsi_oversold',30)),
                overbought=float(v.get('rsi_overbought',70)),exit_rule=v.get('rsi_exit_rule','overbought'),
                max_weight=v['risk'],research_start=v['start'],research_end=v['end'],
                warmup_sessions=int(v.get('rsi_warmup_sessions',int(v.get('rsi_window',14))+1)),
                history_start=v.get('rsi_history_start') or None)
    if fee_multiple not in (1,2,3):raise ValueError('无效费用压力倍数')
    if fee_multiple != 1:
        for key in ('open_cost','close_cost','min_cost'):v[key]*=fee_multiple
    strategy_kind=getattr(cls,'STRATEGY_KIND','custom' if code_driven else v.get('strategy_kind','ma'))
    v['strategy_kind']=strategy_kind
    if strategy_kind=='rsi' and (freq!='day' or v['deal_price']!='open'):raise ValueError('RSI原策略仅支持next_open')
    mode=v.get('universe_mode','code' if code_driven else 'single')
    universe_info={'mode':mode}
    if mode=='all':
        if minute:raise ValueError('全市场组合回测目前仅支持日线')
        from market_backtest import make_market_strategy
        original=(ROOT/'strategies/dual_ma.py').read_text(encoding='utf-8-sig')
        fast_ma=not strategy_file or Path(strategy_file).read_text(encoding='utf-8-sig')==original
        strategy,codes,universe_info=make_market_strategy(cls,strategy_kwargs,v['provider'],v['start'],v['end'],
            max_positions=v.get('max_positions',5),max_weight=v.get('max_weight',.2),fast_ma=fast_ma)
        from market_data import prepare_market_data
        options=init_kwargs(v['provider']);options['feature_provider']=prepare_market_data(v['provider'],codes)
        qlib.init(**options);strategy.prepare()
        v.update(single_stock=v.get('stock','SZ000001'),stock='ALL',codes=codes)
    elif mode=='single' and 'universe_mode' in v:
        from market_backtest import override_single_strategy
        strategy,codes=override_single_strategy(cls,strategy_kwargs,v['stock'])
        strategy_kwargs={**strategy_kwargs,'stock':v['stock']}
    else:
        strategy=cls(**strategy_kwargs)
        codes=strategy_codes(strategy,declared_codes) if code_driven else [v['stock']]
    if code_driven and mode!='all':
        v.update(stock=codes[0],codes=codes,strategy_kwargs=strategy_kwargs)
    v['universe_mode']=mode
    universe_info['universe_count']=len(codes)
    universe_info['implementation_sha256']={name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in ('market_backtest.py','market_data.py')}
    universe_info['signal_contract']='per_symbol_previous_session; shared_cash_no_future_proceeds' if mode=='all' else 'strategy_defined'
    executor=SettlementExecutor(time_per_step=freq,generate_portfolio_metrics=True)
    print('开始独立回测',v.get('name','双均线'),v['stock'],v['start'],v['end'],flush=True)
    exchange={'freq':freq,'codes':codes,'deal_price':v['deal_price'],'limit_threshold':v['limit_threshold'],'open_cost':v['open_cost'],'close_cost':v['close_cost'],'min_cost':v['min_cost'],'trade_unit':100}
    indexed=data_source.get('feature_provider', {}).get('class') in ('IndexedMinuteFeatureProvider','DailyFeatureProvider')
    if minute:
        exchange['volume_threshold']=('current',f"$volume * {v.get('volume_participation',.1)}")
    if minute or (indexed and v['deal_price']=='open'):
        price='$'+v['deal_price'];threshold=v['limit_threshold']
        quality_gate='($tradable < 1) | ' if indexed else ''
        exchange['limit_threshold']=(f'{quality_gate}($prev_close <= 0) | ({price}/$prev_close >= {1+threshold})',
                                     f'{quality_gate}($prev_close <= 0) | ({price}/$prev_close <= {1-threshold})')

    from safe_execution import safe_exchange_kwargs, VERSION as EXECUTION_SAFETY_VERSION
    exchange=safe_exchange_kwargs(v['provider'],v['start'],end,exchange)
    portfolio,_=backtest(start_time=v['start'],end_time=end,strategy=strategy,executor=executor,
        account=v['cash'],benchmark=pd.Series(0.,index=pd.DatetimeIndex(D.calendar(start_time=v['start'],end_time=end,freq=freq))) if minute or not v.get('benchmark') else v['benchmark'],exchange_kwargs=exchange)
    report,positions=portfolio['1day' if not minute else freq]
    from storage import json_value,atomic_json
    signals=json_value(getattr(strategy,'signal_log',[]))
    if not isinstance(signals,list) or any(not isinstance(item,dict) for item in signals):raise ValueError('signal_log须为记录字典列表')
    minute_report=report.copy() if minute else None
    minute_positions=positions if minute else None
    if minute:
        from minute_backtest import daily_accounting
        report,positions=daily_accounting(report,positions,v['cash'],v.get('benchmark'),v['start'],v['end'])
    if report.empty:raise RuntimeError('无回测记录')
    if not signals and not code_driven and mode!='all':raise RuntimeError('策略没有有效信号日志，可能历史数据不足或策略接口不完整')
    statements,trades=build_settlements(report,positions,executor.executions,signals,v['cash'])
    out=Path(output) if output else ROOT/'results'/v.get('database_id','historical')/('dual_ma_'+datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    out.mkdir(parents=True,exist_ok=True)
    source=Path(strategy_file) if strategy_file else ROOT/('strategies/daily_ma_minute.py' if minute else 'strategies/dual_ma.py');code=source.read_text(encoding='utf-8-sig')
    (out/'strategy.py').write_text(code,encoding='utf-8')
    if minute:
        minute_report.to_csv(out/'minute_report.csv',encoding='utf-8-sig');pd.to_pickle(minute_positions,out/'minute_positions.pkl')
        minute_quotes=D.features([v['stock']],['$open','$high','$low','$close','$volume','$factor'],start_time=v['start'],end_time=end,freq=freq)
        minute_quotes.to_csv(out/'minute_quotes.csv',encoding='utf-8-sig')
    report.to_csv(out/'report.csv',encoding='utf-8-sig');pd.DataFrame(signals if signals else [],columns=None if signals else ['trade_date','signal_date','signal']).to_csv(out/'signals.csv',index=False,encoding='utf-8-sig')
    if hasattr(strategy,'signal_table'):strategy.signal_table.to_csv(out/'rsi_signals.csv',encoding='utf-8-sig')
    pd.to_pickle(positions,out/'positions.pkl');risk_analysis(report['return']-report['cost'],freq='day').to_csv(out/'risk.csv')
    fields=['$open','$high','$low','$close']
    if mode=='all':quotes=pd.DataFrame(columns=['datetime','instrument','open','high','low','close'])
    else:quotes=D.features([v['stock']],fields,start_time=v['start'],end_time=v['end'],freq='day').reset_index()
    quotes.columns=[str(c).replace('$','') for c in quotes.columns];quotes.to_csv(out/'quotes.csv',index=False)
    atomic_json(out/'universe.json',{'policy':universe_info,'codes':codes,'spans':getattr(strategy,'spans',{})})
    atomic_json(out/'settlements.json',statements)
    atomic_json(out/'trades.json',trades)
    # Human-readable export: do not pretend aggregate fees are broker tax components.
    pd.DataFrame([{k:t.get(k) for k in ['order_id','date','time','symbol','side','quantity','price','value','fee','cash_change','realized_pnl','status','reason']} for t in trades],columns=['order_id','date','time','symbol','side','quantity','price','value','fee','cash_change','realized_pnl','status','reason']).to_csv(out/'trades.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame([{k:day[k] for k in ['date','opening_equity','closing_equity','opening_cash','closing_cash','market_value','daily_pnl','fees','buy_value','sell_value','realized_pnl','unrealized_pnl','explanation']} for day in statements]).to_csv(out/'settlements.csv',index=False,encoding='utf-8-sig')
    from pit import fixed_strategy_timing
    timing=fixed_strategy_timing(signals,trades,calendar)
    perf=performance(report,v['cash'],trades)
    if not v.get('benchmark'):
        for field in ['benchmark_return','benchmark_annualized_return','excess_return','alpha','beta','information_ratio']:perf[field]=None
    summary={'strategy_kind':strategy_kind,'strategy_branch':v.get('strategy_branch','free'),'signal_description':'RSI收盘穿越信号' if strategy_kind=='rsi' else '代码定义信号' if code_driven else '日均线信号','signal_history_start':getattr(strategy,'signal_history_start',None),'database_id':data_source.get('database_id','historical'),'database_name':data_source.get('database_name','分库前历史数据'),'database_sources':data_source.get('database_sources',[]),'strategy_name':v.get('name','双均线'),'stock':v['stock'],'codes':codes,'universe_mode':mode,'universe_count':len(codes),'universe_policy':universe_info,'short_days':getattr(strategy,'short_window',v.get('short_window')),'long_days':getattr(strategy,'long_window',v.get('long_window')),
       'signal_frequency':('code_defined' if code_driven and strategy_kind=='custom' else 'day'),'execution_frequency':freq,'minute_bars':len(minute_report) if minute else None,'execution':('code-defined signals, ' if code_driven else 'previous-session daily signals, ')+freq+' execution '+v['deal_price'],'days':len(report),
       'golden_crosses':getattr(strategy,'cross_counts',{}).get('golden',sum(int(x.get('cross',0))==1 for x in signals)),'death_crosses':getattr(strategy,'cross_counts',{}).get('death',sum(int(x.get('cross',0))==-1 for x in signals)),
       'buy_signals':sum(x.get('signal')=='buy' for x in signals),'sell_signals':sum(x.get('signal')=='sell' for x in signals),
       'net_return':perf['net_return'],'max_drawdown':perf['max_drawdown'],'performance':perf,'ledger_complete':True,
       'code_sha256':hashlib.sha256(code.encode()).hexdigest(),'output':str(out),'settings':v,'data_catalog_id':data_source.get('catalog_id'),'data_quality_version':data_source.get('quality_version'),'pit_signal_timing':timing,'execution_safety':{'version':EXECUTION_SAFETY_VERSION,'real_limits':data_source.get('database_id')=='bigquant','delisting_policy':'stop_unresolved_held_terminal_value' if data_source.get('database_id')=='bigquant' else 'legacy_contract'}}
    # Completion marker is published last, atomically.
    summary=json_value(summary)
    atomic_json(out/'summary.json',summary)
    print('回测完成，交割对账通过',len(statements),'日',len(trades),'笔订单',str(out),flush=True)
    return summary


def main():
    from subdatabases import default_provider
    p=argparse.ArgumentParser(description='Qlib daily MA crossover with settlement statements')
    p.add_argument('--freq',choices=['day','1min','5min'],default='day');p.add_argument('--volume-participation',type=float,default=.1)
    p.add_argument('--universe-mode',choices=['single','all'],default='single');p.add_argument('--max-positions',type=int,default=5);p.add_argument('--max-weight',type=float,default=.2)
    p.add_argument('--stock',default='SZ000001');p.add_argument('--start',default='2025-01-01');p.add_argument('--end',default='2025-12-31')
    p.add_argument('--provider',default=str(default_provider()));p.add_argument('--cash',type=float,default=1000000);p.add_argument('--risk',type=float,default=.95)
    p.add_argument('--short-window',type=int,default=5);p.add_argument('--long-window',type=int,default=20)
    p.add_argument('--benchmark',default='SH000852');p.add_argument('--deal-price',choices=['open','close','vwap'],default='open')
    p.add_argument('--open-cost',type=float,default=.0005);p.add_argument('--close-cost',type=float,default=.0015);p.add_argument('--min-cost',type=float,default=5);p.add_argument('--limit-threshold',type=float,default=.095)
    v=vars(p.parse_args());v['name']='双均线';v['code']=(ROOT/('strategies/dual_ma.py' if v['freq']=='day' else 'strategies/daily_ma_minute.py')).read_text(encoding='utf-8-sig')
    import sys
    sys.path.insert(0,str(ROOT/'web'));from independent import normalize
    v=normalize(v);v.pop('code',None);print(json.dumps(execute(v),ensure_ascii=False,indent=2))

if __name__=='__main__':main()


