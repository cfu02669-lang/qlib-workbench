"""Real-engine acceptance of the free-code configuration contract."""
import json
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'web')]
from independent import normalize,result_detail
from run_dual_ma import execute
from subdatabases import database

AUDIT=ROOT/'audits/free_code_settings_20261110'
AUDIT.mkdir(parents=True,exist_ok=True)
CODE='''from qlib.strategy.base import BaseStrategy
from qlib.backtest.decision import Order, TradeDecisionWO

BACKTEST_CONFIG = {
    'exchange_kwargs': {'open_cost': 0.0003, 'close_cost': 0.0013, 'min_cost': 1.0},
    'codes': ['SH601857', 'SZ000001'],
}

class Strategy(BaseStrategy):
    def __init__(self):
        self.stock = 'SH601857'
        super().__init__()

    def generate_trade_decision(self, execute_result=None):
        step = self.trade_calendar.get_trade_step()
        start, end = self.trade_calendar.get_step_time(step)
        if step not in (0, 3):
            return TradeDecisionWO([], self)
        exchange, position = self.trade_exchange, self.trade_position
        direction = Order.BUY if step == 0 else Order.SELL
        if not exchange.is_stock_tradable(self.stock, start, end, direction):
            return TradeDecisionWO([], self)
        factor = exchange.get_factor(self.stock, start, end)
        amount = exchange.round_amount_by_trade_unit(1000., factor) if step == 0 else position.get_stock_amount(self.stock)
        if amount <= 0:
            return TradeDecisionWO([], self)
        return TradeDecisionWO([Order(self.stock, amount, direction, start, end)], self)
'''

def run():
    results=[]
    for dbid in ('legacy_three','bigquant'):
        path=AUDIT/(dbid+'_strategy.py');path.write_text(CODE,encoding='utf-8')
        # Deliberately stale/invalid form values must neither validate nor override code.
        request=dict(strategy_branch='free',database_id=dbid,provider=database(dbid)['provider'],
            code=CODE,name='Free code parameter acceptance',start='2018-01-01',end='2018-01-12',
            cash=100000.,benchmark='SH000300',freq='day',stock='SZ999999',short_window=20,
            long_window=5,risk=99,open_cost=-1,deal_price='invalid')
        settings=normalize(request);settings.pop('code')
        assert 'stock' not in settings and 'risk' not in settings
        out=AUDIT/dbid
        summary=execute(settings,path,out)
        detail=result_detail(out)
        assert summary['stock']=='SH601857'
        assert summary['codes']==['SH601857','SZ000001']
        assert summary['settings']['strategy_kwargs']=={}
        assert summary['settings']['open_cost']==.0003
        assert summary['settings']['close_cost']==.0013
        assert summary['settings']['min_cost']==1.
        assert summary['short_days'] is None and summary['long_days'] is None
        assert summary['pit_signal_timing']['status']=='incomplete'
        assert len(detail['trades'])==2
        assert all(t['symbol']=='SH601857' for t in detail['trades'])
        for t in detail['trades']:
            rate=.0003 if t['side']=='buy' else .0013
            assert abs(t['fee']-max(1.,t['value']*rate))<1e-7
        assert all(abs(d['cash_reconciliation_error'])<.02 for d in detail['settlements'])
        assert '代码快照定义' in detail['definitions']['execution']
        results.append(dict(database=dbid,days=summary['days'],trades=len(detail['trades']),
            stock=summary['stock'],codes=summary['codes'],configuration_mode='code',
            fee_configuration_verified=True,ledger_verified=True))

    dbid='bigquant';code=(ROOT/'strategies/rsi_wilder.py').read_text(encoding='utf-8')
    settings=normalize(dict(strategy_branch='free',database_id=dbid,provider=database(dbid)['provider'],
        code=code,name='RSI constructor default acceptance',start='2018-01-01',end='2018-12-31',
        cash=100000.,benchmark='SH000852',freq='day',stock='SZ000001',risk=.95,rsi_window=21))
    settings.pop('code')
    summary=execute(settings,ROOT/'strategies/rsi_wilder.py',AUDIT/'rsi_defaults')
    assert summary['stock']=='SH601857'
    assert summary['settings']['strategy_kwargs']=={'research_start':'2018-01-01','research_end':'2018-12-31'}
    results.append(dict(database=dbid,strategy='rsi',days=summary['days'],
        constructor_defaults_preserved=True,stock=summary['stock']))
    (AUDIT/'verification.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(results,ensure_ascii=False))

if __name__=='__main__':run()
