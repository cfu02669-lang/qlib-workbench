exec(Path('analysis_latest_excess.py').read_text(encoding='utf-8').split('base=targets(5,20)')[0])
# Faster equivalent simulator to construct descriptive circular-timing controls.
base=targets(5,20);prev=d.adjclose.shift().reindex(p).to_numpy();arrays=list(zip(x.adjopen.to_numpy(),x.adjclose.to_numpy(),x.factor32.to_numpy(),prev,x.volume.to_numpy()))
def fast(tar):
 cash=cash0;h=0
 for z,(op,cl,f,pc,vol) in zip(tar,arrays):
  if vol<=0:continue
  if z and h<=1e-12 and op/pc<1.095:
   a=np.floor(max(0,cash*.95-5)/(pc*1.0005)*f/100)*100/f;a=min(a,np.floor(cash/(op*1.0005)*f/100)*100/f);fee=max(5,a*op*.0005)
   if a>0 and cash>=a*op+fee:cash-=a*op+fee;h=a
  elif not z and h>0 and op/pc>.905:cash+=h*op-max(5,h*op*.0015);h=0
 return (cash+h*arrays[-1][1])/cash0-1
rng=np.random.default_rng(20261109);shifts=rng.choice(np.arange(21,len(p)-21),size=300,replace=False);null=np.array([fast(np.roll(base,int(k))) for k in shifts]);observed=fast(base)
# Extra diagnose: price-only fixed original shares, no dividends; explicitly not a total-return counterfactual.
cash=cash0;h=0.;vals=[]
for state,(day,row) in zip(base,x.iterrows()):
 if state and h==0:
  pc=rawclose.shift().loc[day];qty=np.floor(max(0,cash*.95-5)/(pc*1.0005)/100)*100;qty=min(qty,np.floor(cash/(row.open*1.0005)/100)*100);fee=max(5,qty*row.open*.0005)
  if qty>0 and cash>=qty*row.open+fee:cash-=qty*row.open+fee;h=qty
 elif not state and h>0:cash+=h*row.open-max(5,h*row.open*.0015);h=0
 vals.append(cash+h*row.close)
# match original quotes and signals against old source, not only reusing same new prices.
legacy=json.loads((ROOT/'data/subdatabases/legacy_three/source.json').read_text(encoding='utf-8'));o=pd.concat([pd.read_parquet(a['path'],filters=[('code','=','601857')]) for a in legacy['partitions'].values()]).set_index(pd.to_datetime(pd.concat([pd.read_parquet(a['path'],columns=['day'],filters=[('code','=','601857')]) for a in legacy['partitions'].values()]).day))
o=o.loc[~o.index.duplicated()];common=x.index.intersection(o.index);prices=(x.loc[common,['open','high','low','close']]-o.loc[common,['open','high','low','close']]).abs();oldchange=o.existing_factor.pct_change();newchange=d.factor.pct_change();factor_delta=(oldchange.reindex(common)-newchange.reindex(common)).abs()
# Participation of fills relative to full daily volume is only an optimistic liquidity reference.
actual=json.loads((run/'trades.json').read_text(encoding='utf-8'));part=[z['quantity']/d.loc[pd.Timestamp(z['date']),'volume'] for z in actual];div=__import__('data_access').read_bigquant_table('cn_stock_dividend',filters=[('instrument','=','601857.SH')],start='2017-01-01',end='2026-10-31',provider=s['settings']['provider']);div.to_csv(out/'dividends.csv',index=False)
result={'circular_timing_controls':{'n':len(null),'median':float(np.median(null)),'p05':float(np.quantile(null,.05)),'p95':float(np.quantile(null,.95)),'maximum':float(null.max()),'fraction_at_least_observed':float((null>=observed).mean()),'warning':'descriptive exposure-calendar phase shifts, not independent random strategies or valid selection-adjusted p-values'},'fixed_raw_shares_excluding_all_distributions_return':float(vals[-1]/cash0-1),'cross_original_source':{'days':len(common),'ohlc_max_abs_difference':float(prices.max().max()),'ohlc_gt_cent_keys':int(prices.gt(.010001).any(axis=1).sum()),'factor_change_gt_0_001':int(factor_delta.gt(.001).sum())},'full_daily_volume_participation_max':float(max(part)),'full_daily_volume_participation_median':float(np.median(part)),'dividend_events':len(div),'last_open_buy':actual[-1],'ending_holdings':ss[-1]['holdings']}
(out/'extended_checks.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,default=str),encoding='utf-8');print(json.dumps(result,ensure_ascii=False,indent=2,default=str))
