from pathlib import Path
import json, numpy as np,pandas as pd
ROOT=Path.cwd();run=ROOT/'results/bigquant/dual_ma_20261109_222805_807488';out=ROOT/'analysis/latest_excess_20261109';out.mkdir(parents=True,exist_ok=True)
s=json.loads((run/'summary.json').read_text(encoding='utf-8'));r=pd.read_csv(run/'report.csv',parse_dates=['datetime']).set_index('datetime');t=pd.read_csv(run/'trades.csv');ss=json.loads((run/'settlements.json').read_text(encoding='utf-8'));sig=pd.read_csv(run/'signals.csv');meta=json.loads((Path(s['settings']['provider'])/'source.json').read_text(encoding='utf-8'))
d=pd.concat([pd.read_parquet(v['path'],filters=[('code','=','601857')]) for v in meta['partitions'].values()]).sort_values('day');d.index=pd.to_datetime(d.day)
d['factor']=d.existing_factor;d['adjclose']=(d.close*d.factor).astype('float32').astype(float);d['adjopen']=(d.open*d.factor).astype('float32').astype(float);d['factor32']=d.factor.astype('float32').astype(float)
x=d.loc[r.index].copy();cash0=s['settings']['cash'];p=r.index
annual=[]
for y,g in r.groupby(r.index.year):
 prev=r.account.shift(fill_value=cash0).loc[g.index[0]]
 q=x.loc[g.index]
 annual.append({'year':int(y),'strategy_return':float(g.account.iloc[-1]/prev-1),'benchmark_return':float((1+g.bench).prod()-1),'stock_close_return':float(d.adjclose.loc[g.index[-1]]/d.adjclose.shift().loc[g.index[0]]-1),'pnl':float(g.account.iloc[-1]-prev),'invested_days':int(g.value.gt(1).sum()),'days':len(g)})
rounds=[];buy=None
for z in json.loads((run/'trades.json').read_text(encoding='utf-8')):
 if z['side']=='buy':buy=z
 elif buy:
  rounds.append({'buy':buy['date'],'sell':z['date'],'pnl':z['realized_pnl'],'return_on_cost':z['realized_pnl']/(buy['value']+buy['fee']),'holding_days':z.get('holding_days'),'entry_value':buy['value']});buy=None
rounds=pd.DataFrame(rounds).sort_values('pnl',ascending=False);rounds.to_csv(out/'rounds.csv',index=False)
# independent same-source account simulator. Keeps adjusted units; raw lots and fees at fills.
fullclose=d.adjclose;rawclose=d.close

def targets(a,b,raw=False,delay=0):
 prices=rawclose if raw else fullclose;fast=prices.rolling(a).mean();slow=prices.rolling(b).mean();cross=np.where((fast.shift()<=slow.shift())&(fast>slow),1,np.where((fast.shift()>=slow.shift())&(fast<slow),-1,0))
 signals=pd.Series(cross,index=d.index).shift(1+delay).reindex(p).fillna(0).to_numpy();tar=[];state=False
 for c in signals:
  if c:state=c>0
  tar.append(state)
 return np.array(tar)

def replay(target,fee_mult=1,slip=0,execution='open'):
 cash=cash0;held=0.;nav=[];fills=0
 for i,day in enumerate(p):
  row=x.loc[day];f=row.factor32;price=row.adjopen if execution=='open' else row.adjclose;prev=d.adjclose.shift().loc[day]
  tradable=bool(row.volume>0 and np.isfinite(price) and prev>0)
  if tradable and target[i] and held<=1e-12 and price/prev<1.095:
   amount=max(0,cash*.95-5)/(prev*(1+.0005*fee_mult+slip));amount=np.floor(amount*f/100)*100/f
   affordable=np.floor((cash/(price*(1+.0005*fee_mult+slip)))*f/100)*100/f;amount=min(amount,affordable)
   fee=max(5*fee_mult,amount*price*(.0005*fee_mult+slip))
   if amount>0 and cash>=amount*price+fee:cash-=amount*price+fee;held=amount;fills+=1
  elif tradable and not target[i] and held>0 and price/prev>1-.095:
   fee=max(5*fee_mult,held*price*(.0015*fee_mult+slip));cash+=held*price-fee;held=0.;fills+=1
  nav.append(cash+held*row.adjclose)
 nav=np.array(nav);rets=nav/np.r_[cash0,nav[:-1]]-1
 return {'return':float(nav[-1]/cash0-1),'max_drawdown':float(np.min(nav/np.maximum.accumulate(np.r_[cash0,nav])[1:]-1)),'fills':fills},nav
base=targets(5,20);replayed,nav=replay(base)
checks={'return_recomputed':float((1+r['return']-r.cost).prod()-1),'benchmark_recomputed':float((1+r.bench).prod()-1),'account_identity_max_error':float((r.account-r.cash-r.value).abs().max()),'replay_max_equity_error':float(np.max(np.abs(nav-r.account.to_numpy()))),'replay':replayed,'signal_target_matches':bool(np.array_equal(base,sig.target_long.to_numpy())),'min_cash':float(r.cash.min()),'max_equity_exposure':float((r.value/r.account).max())}
checks['cash_flow_max_error']=max(abs(z['closing_cash']-z['opening_cash']-sum(q['cash_change'] for q in z['trades'])) for z in ss)
variants={}
for a,b in [(4,16),(5,15),(5,20),(5,25),(10,20),(10,30),(10,40)]:variants[f'MA{a}_{b}']=replay(targets(a,b))[0]
for label,kwargs in [('fees_2x',{'fee_mult':2}),('fees_3x',{'fee_mult':3}),('extra_10bp_each_side',{'slip':.001}),('extra_30bp_each_side',{'slip':.003}),('close_execution',{'execution':'close'})]:variants[label]=replay(base,**kwargs)[0]
variants['raw_price_signals']=replay(targets(5,20,raw=True))[0];variants['one_more_day_delay']=replay(targets(5,20,delay=1))[0]
# terminal wealth decomposition, matched start: previous close for equal benchmarking convention.
first=p[0];last=p[-1];previous=d.index[d.index<first][-1]
bh=float(d.loc[last,'adjclose']/d.loc[previous,'adjclose']-1);bhopen=float(x.adjclose.iloc[-1]/x.adjopen.iloc[0]-1)
profits=float(r.account.iloc[-1]-cash0);fees=float(t.fee.sum());lastpos=ss[-1]['holdings'];unreal=sum(h['unrealized_pnl'] for h in lastpos)
answer={'run':str(run),'checks':checks,'annual':annual,'buy_hold_adjusted_previous_close':bh,'buy_hold_adjusted_first_open':bhopen,'raw_stock_close_return':float(x.close.iloc[-1]/d.loc[previous,'close']-1),'strategy_minus_stock_pp':s['net_return']-bh,'stock_minus_index_pp':bh-s['performance']['benchmark_return'],'relative_wealth_excess':(1+s['net_return'])/(1+s['performance']['benchmark_return'])-1,'avg_exposure':float((r.value/r.account).mean()),'invested_days':int(r.value.gt(1).sum()),'cash_days':int(r.value.le(1).sum()),'fees':fees,'turnover_notional':float(t.value.sum()),'net_profit':profits,'realized_pnl':float(rounds.pnl.sum()),'open_position_unrealized':unreal,'top5_rounds':rounds.head(5).to_dict('records'),'top5_pnl_share':float(rounds.head(5).pnl.sum()/profits),'top10_pnl_share':float(rounds.head(10).pnl.sum()/profits),'variants':variants,'source_factor_changes':int(d.loc[p].factor.diff().abs().gt(1e-7).sum()),'large_adj_daily_changes':d.loc[p].loc[d.adjclose.pct_change().abs().gt(.095),['day','close','factor','adjclose']].to_dict('records')}
pd.DataFrame(annual).to_csv(out/'annual.csv',index=False);(out/'diagnosis.json').write_text(json.dumps(answer,ensure_ascii=False,indent=2,default=str),encoding='utf-8');print(json.dumps(answer,ensure_ascii=False,indent=2,default=str))
