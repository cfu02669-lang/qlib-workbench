"""Real Qlib execution and source-signal identity acceptance for the RSI port."""
from pathlib import Path
import sys,json
import numpy as np
import pandas as pd
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT),str(ROOT/'web')]
from independent import normalize,classic_template
from subdatabases import databases
from run_dual_ma import execute
from strategies.rsi_wilder import rsi_signal_table

def main():
 out=ROOT/'audits/rsi_classic_20261110';out.mkdir(parents=True,exist_ok=True)
 results={}
 for db in databases():
  rule='overbought'
  v=normalize(dict(database_id=db['id'],provider=db['provider'],strategy_branch='classic',strategy_id='rsi_wilder',stock='SH601857',start='2018-01-01',end='2018-12-31',cash=100000,benchmark='SH000300' if db['id']=='legacy_three' else 'SH000852',rsi_history_start='2017-01-01'))
  code=v.pop('code');assert v['risk']==1.0
  summary=execute(v)
  folder=Path(summary['output']);signals=pd.read_csv(folder/'rsi_signals.csv',parse_dates=['signal_date']).set_index('signal_date')
  assert len(signals)==243 and summary['strategy_kind']=='rsi' and summary['strategy_branch']=='classic' and summary['ledger_complete']
  assert summary['pit_signal_timing']['status']=='verified'
  import qlib
  from qlib.data import D
  c=D.features(['SH601857'],['$close'],start_time=summary['signal_history_start'],end_time=v['end']).loc['SH601857','$close']
  expected=rsi_signal_table(c,v['start'],v['end'],14,30,70,'overbought',1)
  np.testing.assert_allclose(signals.rsi,expected.rsi,atol=1e-12,equal_nan=True)
  assert signals.signal.tolist()==expected.signal.tolist()
  np.testing.assert_allclose(signals.target_weight,expected.target_weight,equal_nan=True)
  trades=json.loads((folder/'trades.json').read_text(encoding='utf-8'))
  assert all(t['date']!='2018-01-02' for t in trades)
  results[db['id']]={'run':folder.name,'days':summary['days'],'trades':len(trades),'return':summary['net_return'],'signals_equal':True,'history_start':summary['signal_history_start']}
  if db['id']=='bigquant':
   vv={**v,'rsi_exit_rule':'midline','name':'RSI中线退出验收'}
   mid=execute(vv,output=out/'midline')
   assert mid['ledger_complete'] and mid['pit_signal_timing']['status']=='verified'
   results['midline']={'days':mid['days'],'return':mid['net_return']}
 bad=dict(database_id=databases()[1]['id'],provider=databases()[1]['provider'],strategy_branch='classic',strategy_id='rsi_wilder',code=classic_template('rsi_wilder')['code']+'\n#changed')
 try:normalize(bad)
 except ValueError:pass
 else:raise AssertionError('Classic template was editable')
 for change in [dict(deal_price='close'),dict(rsi_window=1),dict(rsi_exit_rule='invalid'),dict(rsi_oversold=60)]:
  try:normalize({**bad,'code':classic_template('rsi_wilder')['code'],**change})
  except ValueError:pass
  else:raise AssertionError(change)
 (out/'verification.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(results,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
