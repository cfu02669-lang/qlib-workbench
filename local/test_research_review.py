"""Causal, execution and Agent boundary cases for unified research reviews."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from experiment_tracker import ExperimentTracker
from research_methods import causal_model_check, factor_diagnostics, rank_features, risk_proposal
from research_review import audit_panel, forward_evaluate
from workbench_api import Workbench, describe


def fixture():
    clock=pd.Timestamp('2024-03-01T12:00:00Z')
    return {'instrument':'SH600000','effective_at':clock-pd.Timedelta(hours=2),
            'available_at':clock-pd.Timedelta(hours=1),'decision_at':clock,
            'label_end':clock+pd.Timedelta(days=1),'label_available_at':clock+pd.Timedelta(days=2),
            'member':True,'member_effective_from':clock-pd.Timedelta(days=15),
            'member_effective_to':clock+pd.Timedelta(days=15),'member_available_at':clock-pd.Timedelta(days=15),
            'price_basis':'pit_adjusted','adjustment_available_at':clock-pd.Timedelta(minutes=30),
            'corporate_action_status':'none_known_as_of','corporate_action_available_at':clock-pd.Timedelta(minutes=10),
            'source_vintage':'declared_test','momentum':.2,'label':.01}


class ResearchReviewTest(unittest.TestCase):
    def test_future_and_duplicate_rows_cannot_enter(self):
        first=fixture()
        future={**first,'instrument':'SH600001','available_at':'2024-03-01T15:00:00Z'}
        duplicate={**first,'instrument':'SH600002'}
        report,panel=audit_panel(pd.DataFrame([first,future,duplicate,duplicate]),
                                {'features':['momentum'],'as_of':'2024-04-01T12:00:00Z'})
        self.assertEqual(report['admitted_rows'],1)
        self.assertEqual(report['failed_checks']['unique'],2)
        self.assertFalse(report['vendor_publication_certified'])
        self.assertEqual(panel.instrument.tolist(),['SH600000'])

    def test_outcome_maturity_does_not_choose_the_decision_universe(self):
        first = fixture()
        pending = {**first, 'instrument':'SH600001','momentum':.8,
                   'label_available_at':'2024-04-02T00:00:00Z','label':.9}
        future = {**pending, 'instrument':'SH600002','decision_at':'2024-04-01T13:00:00Z',
                  'member_effective_to':'2024-04-02T00:00:00Z'}
        report,panel = audit_panel(pd.DataFrame([first,pending,future]),
                                  {'features':['momentum'],'as_of':'2024-04-01T12:00:00Z'})
        self.assertEqual(report['admitted_rows'],2)
        self.assertEqual(report['observed_label_rows'],1)
        self.assertEqual(report['pending_label_rows'],1)
        self.assertEqual(report['failed_checks']['decision_cutoff'],1)
        self.assertEqual(rank_features(panel,['momentum']).momentum.tolist(),[0,.5])
        self.assertTrue(pd.isna(panel.loc[1,'label']))
        self.assertTrue(pd.isna(panel.loc[1,'label_available_at']))

    def test_raw_and_point_in_time_adjusted_cannot_be_mixed(self):
        first=fixture()
        second={**first,'instrument':'SH600001','price_basis':'raw'}
        report,panel=audit_panel(pd.DataFrame([first,second]),
                                 {'features':['momentum'],'as_of':'2024-04-01T12:00:00Z'})
        self.assertEqual(report['status'],'mixed_price_basis')
        self.assertIsNone(panel)

    def test_rolling_respects_label_availability_and_failed_hypotheses(self):
        rng=np.random.default_rng(3)
        dates=pd.bdate_range('2024-01-01',periods=72,tz='UTC')
        data=pd.DataFrame({'decision_at':dates.repeat(8),'x':rng.normal(size=576),'y':rng.normal(size=576),
                           'label':rng.normal(size=576)})
        data['label_available_at']=data.decision_at+pd.Timedelta(days=4)
        options={'features':['x','y'],'baseline_feature':'x','failed_candidates':['missing_trial'],
                 'development_end':dates[36].isoformat(),'bootstrap_runs':64,'block':8,'seed':2,'train_dates':22}
        report,results=causal_model_check(data,options)
        self.assertGreater(report['evaluation_dates'],30)
        self.assertTrue((results.last_training_label_available_at<results.decision).all())
        factor,_=factor_diagnostics(data,options)
        test=factor['out_of_development_rank_ic']
        self.assertEqual(test['family_size'],3)
        self.assertEqual(test['contrasts'][-1]['status'],'unavailable')

    def test_incremental_comparison_and_clusters_preserve_failed_candidates(self):
        dates = pd.bdate_range('2024-01-01',periods=52,tz='UTC')
        x = np.tile([-2,-1,0,1,2],len(dates))
        y = np.tile([-1,2,0,-2,1],len(dates))
        data = pd.DataFrame({'decision_at':dates.repeat(5),'x':x,'copy':-x,'y':y,'label':x+y})
        options={'features':['x','copy','y'],'baseline_feature':'x','failed_candidates':['failed'],
                 'development_end':dates[16].isoformat(),'bootstrap_runs':64,'block':8,'seed':2}
        result,daily = factor_diagnostics(data,options)
        self.assertIn(['x','copy'],result['development_clusters']['groups'])
        self.assertIn(['y'],result['development_clusters']['groups'])
        self.assertTrue(daily['rank/copy'].isna().all())
        self.assertTrue((daily['rank/y']>daily['rank/x']).all())
        self.assertEqual(result['out_of_development_rank_ic']['contrasts'][-1]['status'],'unavailable')
        self.assertEqual(sum(period['effects'][0]['paired_dates'] for period in result['subperiod_stability']),0)
        self.assertFalse(result['independent_evidence'])

    def test_risk_engine_checks_actual_bounds(self):
        rng=np.random.default_rng(7)
        days=pd.bdate_range('2024-01-01',periods=50,tz='UTC')
        frame=pd.DataFrame(rng.normal(0,.01,(len(days),4)),index=days,columns=list('ABCD'))
        metadata=pd.DataFrame({'instrument':list('ABCD'),'available_at':[days[0]]*4,
                               'industry':['X','X','Y','Y'],'beta':[.85,.95,1.05,1.1]})
        options={'as_of':days[-1].isoformat(),'min_beta':.88,'max_beta':1.04,'industry_cap':.58,
                 'max_weight':.4,'pca_components':2,'shrinkage':.2}
        output,weights=risk_proposal(frame,metadata,options)
        self.assertEqual({row['status'] for row in output.values()},{'optimal'})
        np.testing.assert_allclose(weights.groupby('method').weight.sum(),[1,1],atol=1e-5)
        self.assertTrue((weights.weight<=.40001).all())

    def test_forward_rows_are_immutable_and_not_recounted(self):
        identity='a'*64
        with TemporaryDirectory() as directory:
            path=Path(directory,'outcomes.csv')
            path.write_text('fixture',encoding='utf-8')
            tracker=ExperimentTracker(Path(directory,'ledger.sqlite3'))
            with tracker.connect() as db:
                db.execute('CREATE TABLE forward_signal(observation_id TEXT, trade_after TEXT, registered_at TEXT, prediction_sha256 TEXT, source_snapshot TEXT)')
                db.execute('INSERT INTO forward_signal VALUES (?,?,?,?,?)',
                           (identity,'2024-01-02T08:00:00Z','2024-01-01T08:00:00Z','b'*64,'fixture'))
            outcomes=pd.DataFrame({'instrument':['A'],'observed_at':['2024-01-03T08:00:00Z'],
                                   'available_at':['2024-01-03T09:00:00Z'],'realized_return':[.01]})
            args={'observation_id':identity,'source_snapshot':'fixture','outcomes':'outcomes.csv'}
            with patch('research_review.source_path',return_value=path):
                first=forward_evaluate(args,pd.Timestamp('2024-01-04T00:00Z'),lambda _:outcomes.copy(),tracker,'job1')
                second=forward_evaluate(args,pd.Timestamp('2024-01-04T00:00Z'),
                                        lambda _:outcomes.copy(),tracker,'job2')
                self.assertEqual((first['new_points'],second['new_points'],second['cumulative_points']),(1,0,1))
                with self.assertRaisesRegex(ValueError,'frozen source snapshot'):
                    forward_evaluate(args|{'source_snapshot':'edited'},pd.Timestamp('2024-01-04T00:00Z'),
                                     lambda _:outcomes.copy(),tracker,'job3')
                path.write_text('changed fixture',encoding='utf-8')
                outcomes.loc[0,'realized_return']=.02
                with self.assertRaisesRegex(ValueError,'already bound'):
                    forward_evaluate(args,pd.Timestamp('2024-01-04T00:00Z'),
                                     lambda _:outcomes.copy(),tracker,'job4')

    def test_discovery_and_cpu_environment_guard(self):
        self.assertIn('corporate_action_available_at',describe('research_review')['inputs']['panel']['required_columns'])
        with TemporaryDirectory() as directory, patch('runtime_identity.compute_inventory',
                                                       return_value={'cuda':{'available':False}}):
            with self.assertRaisesRegex(ValueError,'installed PyTorch'):
                Workbench(directory).submit('backtest',{'model_id':'lstm'},device='cuda')
            self.assertEqual(list(Path(directory).iterdir()),[])
