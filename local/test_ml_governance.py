import copy,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
import yaml
import ml_registry
import ml_governance as governance

ROOT=Path(__file__).resolve().parent


class ModelGovernanceTest(unittest.TestCase):
    def setUp(self):
        self.base=yaml.safe_load((ROOT/'workflow.yaml').read_text(encoding='utf-8'))
        self.config=ml_registry.default_config(self.base,'ridge')

    def final_config(self):
        cfg=copy.deepcopy(self.config)
        cfg['ml_evaluation']={'stage':'final_holdout','holdout':['2024-01-02','2024-12-27']}
        return cfg

    def test_final_dates_are_explicit_and_separated_from_development_labels(self):
        cfg=self.final_config();self.assertEqual(governance.normalize_evaluation(cfg)['stage'],'final_holdout')
        for holdout in [None,['2021-12-31','2022-01-10'],['2022-01-04','2022-01-10']]:
            cfg['ml_evaluation']['holdout']=holdout
            with self.assertRaises(ValueError):governance.normalize_evaluation(cfg)

    def test_final_does_not_train_or_fit_normalization_on_holdout(self):
        cfg=self.final_config();result=governance.evaluation_config(cfg)
        self.assertEqual(result['task']['dataset']['kwargs']['segments']['train'],cfg['task']['dataset']['kwargs']['segments']['train'])
        self.assertEqual(result['task']['dataset']['kwargs']['handler']['kwargs']['fit_end_time'],cfg['task']['dataset']['kwargs']['handler']['kwargs']['fit_end_time'])
        self.assertEqual(result['task']['dataset']['kwargs']['segments']['test'],['2024-01-02','2024-12-27'])
        self.assertEqual(cfg['task']['dataset']['kwargs']['segments']['test'],['2021-01-05','2021-12-31'])
        governance.validate_feature_contract(result)

    def test_static_or_future_feature_loader_cannot_be_injected(self):
        for key,value in [('data_loader',{'class':'FutureLoader'}),('filter_pipe',[{'delist_date':'future'}])]:
            cfg=copy.deepcopy(self.config);cfg['task']['dataset']['kwargs']['handler']['kwargs'][key]=value
            with self.assertRaises(ValueError):governance.validate_feature_contract(cfg)
        cfg=copy.deepcopy(self.config);cfg['task']['dataset']['kwargs']['handler']['kwargs']['fit_end_time']='2021-12-31'
        with self.assertRaisesRegex(ValueError,'训练区间'):governance.validate_feature_contract(cfg)

    def test_future_quote_provider_cannot_bypass_alpha_contract(self):
        cfg=copy.deepcopy(self.config)
        cfg['qlib_init']['feature_provider']={'class':'FutureProvider','module_path':'unsafe'}
        with self.assertRaisesRegex(ValueError,'行情/表达式'):governance.validate_feature_contract(cfg)

    def test_future_expression_window_is_rejected_before_fit(self):
        from types import SimpleNamespace
        parser=SimpleNamespace(get_expression_instance=lambda expression:SimpleNamespace(get_extended_window_size=lambda:(0,1)))
        with patch('qlib.data.data.ExpressionD',parser):
            with self.assertRaisesRegex(ValueError,'未来行情'):governance.validate_feature_contract(self.config,check_expressions=True)

    def test_all_three_membership_windows_are_checked(self):
        cfg=copy.deepcopy(self.config);cfg['qlib_init']['provider_uri']=str(ROOT/'data/subdatabases/bigquant')
        cfg['market']='csi500'
        cfg['ml_segments']={'train':['2018-01-02','2019-12-27'],'valid':['2020-01-03','2020-12-28'],'test':['2021-01-05','2021-06-30']}
        cfg=ml_registry.compose(cfg)
        with self.assertRaisesRegex(ValueError,'train.*历史成分'):governance.validate_workflow(cfg)

    def test_first_final_use_is_consumed_across_models_and_vendors(self):
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp);ledger=folder/'ledger.json';cfg=self.final_config()
            first=governance.claim_evaluation(cfg,folder/'job1',ledger=ledger,history_root=folder)
            self.assertTrue(first['first_local_final_evaluation'])
            self.assertEqual(first['prior_usage_status'],'no_local_overlap_found_external_usage_unverified')
            cfg['ml_model_id']='lasso';cfg['market']='all'
            with self.assertRaisesRegex(ValueError,'已经训练'):governance.claim_evaluation(cfg,folder/'job2',ledger=ledger,history_root=folder)
            cfg['ml_evaluation']['stage']='development';cfg['ml_segments']['test']=['2024-01-02','2024-12-27']
            cfg['ml_evaluation']['holdout']=None
            cfg=ml_registry.compose(cfg)
            repeated=governance.claim_evaluation(cfg,folder/'job3',ledger=ledger,history_root=folder)
            self.assertEqual(repeated['independent_validation_scope'],'development_not_independent')

    def test_historical_training_data_cannot_be_relabelled_holdout(self):
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp);job=folder/'jobs/prior';job.mkdir(parents=True)
            (job/'job.json').write_text(json.dumps({'kind':'backtest','status':'failed'}))
            old=copy.deepcopy(self.config);old['ml_segments']['train']=['2023-01-01','2024-05-31']
            (job/'workflow.yaml').write_text(yaml.safe_dump(old))
            with self.assertRaisesRegex(ValueError,'已经训练'):governance.claim_evaluation(self.final_config(),folder/'current',ledger=folder/'ledger.json',history_root=folder)

    def test_legacy_mlflow_dates_are_read_without_unpickling(self):
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp);params=folder/'mlruns/experiment/run/params';params.mkdir(parents=True)
            (params/'dataset.kwargs.segments.test').write_text("('2024-01-02', '2024-12-27')")
            with self.assertRaises(ValueError):governance.claim_evaluation(self.final_config(),folder/'current',ledger=folder/'ledger.json',history_root=folder)

    def test_parallel_final_claims_only_one_can_consume(self):
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            def claim(number):
                try:governance.claim_evaluation(self.final_config(),folder/str(number),ledger=folder/'ledger.json',history_root=folder);return 'claimed'
                except ValueError:return 'blocked'
            with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(claim,[1,2]))
            self.assertEqual(sorted(results),['blocked','claimed'])
            self.assertEqual(len(json.loads((folder/'ledger.json').read_text())['events']),1)

    def test_corrupt_exposure_ledger_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp);ledger=folder/'ledger.json';ledger.write_text('{bad')
            with self.assertRaises(ValueError):governance.claim_evaluation(self.final_config(),folder/'current',ledger=ledger,history_root=folder)


if __name__=='__main__':unittest.main()
