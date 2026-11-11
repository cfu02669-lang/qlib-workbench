import unittest,tempfile,json
from pathlib import Path
from unittest.mock import patch
import pandas as pd
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from settlement import SettlementExecutor,build_settlements
from safe_execution import SafeSimulatorExecutor as SimulatorExecutor
from qlib.backtest.decision import Order

class Position:
    def __init__(self,amount=0):self.amount=amount
    def get_stock_list(self):return ['SZ000001'] if self.amount else []
    def get_stock_amount(self,symbol):return self.amount
    def get_stock_price(self,symbol):return 10.

class SettlementTest(unittest.TestCase):
    def test_capture_last_step_and_share_conversion(self):
        order=Order('SZ000001',100,Order.BUY,pd.Timestamp('2018-01-02'),pd.Timestamp('2018-01-02'))
        order.deal_amount=100;order.factor=.5
        executor=SettlementExecutor.__new__(SettlementExecutor);executor.executions=[]
        with patch.object(SimulatorExecutor,'_collect_data',return_value=([(order,1000.,5.,10.)],{})):
            executor._collect_data(None)
        self.assertEqual(len(executor.executions),1)
        receipt=executor.executions[0]
        self.assertEqual(receipt['quantity'],50)
        self.assertEqual(receipt['price'],20)
        self.assertEqual(receipt['cash_change'],-1005)
    def test_cash_fees_and_realized_pnl_reconcile(self):
        dates=pd.to_datetime(['2018-01-02','2018-01-03'])
        report=pd.DataFrame({'cash':[899.,1008.],'account':[999.,1008.],'value':[100.,0.],'total_cost':[1.,2.],'return':[0.,10/999],'cost':[.001,1/999]},index=dates)
        base={'symbol':'SZ000001','adjusted_qty':10.,'quantity':10.,'price':10.,'status':'filled'}
        trades=[{**base,'date':'2018-01-02','side':'buy','value':100.,'fee':1.,'cash_change':-101.},
                {**base,'date':'2018-01-03','side':'sell','value':110.,'fee':1.,'cash_change':109.}]
        statements,ledger=build_settlements(report,{dates[0]:Position(10),dates[1]:Position()},trades,[],1000.)
        self.assertEqual(len(statements),2)
        self.assertEqual(ledger[-1]['realized_pnl'],8.)
        self.assertEqual(sum(s['daily_pnl'] for s in statements),8.)
        self.assertTrue(all(abs(s['cash_reconciliation_error'])<.001 for s in statements))
        self.assertEqual(statements[0]['unrealized_pnl'],-1.)
        broken=report.copy();broken.iloc[1,0]+=1
        with self.assertRaises(ValueError):build_settlements(broken,{},trades,[],1000.)
    def test_no_trade_day_is_preserved(self):
        date=pd.Timestamp('2018-01-02');report=pd.DataFrame({'cash':[1000.],'account':[1000.],'value':[0.],'total_cost':[0.],'return':[0.],'cost':[0.]},index=[date])
        statements,trades=build_settlements(report,{date:Position()},[],[],1000.)
        self.assertEqual(len(statements),1);self.assertEqual(statements[0]['trades'],[])
        self.assertIn('当天无实际成交',statements[0]['explanation'])

if __name__=='__main__':unittest.main()
