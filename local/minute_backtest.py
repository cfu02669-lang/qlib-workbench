"""Minute execution output -> daily accounting, without minute annualization."""
import pandas as pd
import numpy as np
from qlib.data import D

def daily_accounting(report,positions,initial_cash,benchmark,start,end):
    clock=report.index.hour*60+report.index.minute
    regular=report[((clock>570)&(clock<=690))|((clock>780)&(clock<=900))]
    if regular.empty:raise ValueError('回测区间没有常规交易时段分钟记录')
    times=regular.groupby(regular.index.normalize()).tail(1).index
    daily=regular.loc[times].copy();daily.index=times.normalize()
    previous=daily['account'].shift(1);previous.iloc[0]=initial_cash
    fees=daily['total_cost'].diff();fees.iloc[0]=daily['total_cost'].iloc[0]
    daily['cost']=fees/previous
    daily['return']=daily['account']/previous-1+daily['cost']
    # Qlib minute turn-over is per bar; aggregate traded notional per daily opening equity.
    if 'total_turnover' in daily:
        traded=daily['total_turnover'].diff();traded.iloc[0]=daily['total_turnover'].iloc[0]
        daily['turnover']=traded/previous
    elif 'turnover' in daily:
        notionals=regular['turnover']*regular['account'].shift(1).fillna(initial_cash)
        daily['turnover']=notionals.groupby(notionals.index.normalize()).sum()/previous
    daily['bench']=np.nan
    if benchmark:
        values=D.features([benchmark],['$close'],start_time=pd.Timestamp(start)-pd.Timedelta(days=15),end_time=end,freq='day')
        if values.empty:raise ValueError('所选基准没有对应日线行情')
        close=values.xs(benchmark,level='instrument')['$close']
        daily['bench']=close.pct_change(fill_method=None).reindex(daily.index)
        if not np.isfinite(daily['bench']).all():raise ValueError('基准在回测期间缺少有效日线，请补齐或将基准留空')
    snapshots={pd.Timestamp(k):v for k,v in positions.items()}
    return daily,{t.normalize():snapshots[t] for t in times}
