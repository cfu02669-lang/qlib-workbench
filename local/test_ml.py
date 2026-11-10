import copy,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import yaml
import ml_registry as registry
from storage import atomic_text

ROOT=Path(__file__).resolve().parent


class ModelBranchesTest(unittest.TestCase):
    def setUp(self):self.base=yaml.safe_load((ROOT/'workflow.yaml').read_text(encoding='utf-8'))
    def test_all_fourteen_contracts_and_temporal_purge(self):
        self.assertEqual(len(registry.MODELS),14)
        for key,entry in registry.MODELS.items():
            cfg=registry.default_config(self.base,key)
            registry.validate_model_config(cfg)
            self.assertEqual(cfg['task']['dataset']['kwargs']['handler']['class'],entry['feature'])
            self.assertEqual(cfg['task']['model']['kwargs']['model_id'],key)
            self.assertEqual(registry.compose(copy.deepcopy(cfg))['ml_segments'],cfg['ml_segments'])
            self.assertLess(cfg['task']['dataset']['kwargs']['segments']['train'][1],cfg['ml_segments']['valid'][0])
    def test_saved_profiles_and_parameter_drafts_are_independent(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(registry,'PROFILES',Path(temp)):
            cfg=registry.build_config(self.base,{'model_id':'ridge','model_params':{'alpha':7.}})
            atomic_text(Path(temp)/'ridge.yaml',yaml.safe_dump(cfg))
            self.assertEqual(registry.load_profile(self.base,'ridge')['ml_parameters']['alpha'],7.)
            self.assertEqual(registry.load_profile(self.base,'lasso')['ml_parameters']['alpha'],.001)
            cfg['ml_parameters']['alpha']=99.
            self.assertEqual(registry.load_profile(self.base,'ridge')['ml_parameters']['alpha'],7.)
    def test_wrong_model_parameters_are_rejected(self):
        for key,value in [('ols',{'learning_rate':.1}),('ridge',{'alpha':float('nan')}),('lstm',{'n_epochs':2.5}),
                          ('transformer',{'d_model':17,'nhead':4})]:
            with self.assertRaises(ValueError):registry.parameters(key,value)
    def test_feature_inputs_cannot_be_silently_mixed(self):
        cfg=registry.default_config(self.base,'lstm')
        cfg['task']['dataset']['kwargs']['handler']['class']='Alpha158'
        with self.assertRaises(ValueError):registry.validate_model_config(cfg)
    def test_overlapping_requested_dates_are_not_silently_repaired(self):
        with self.assertRaisesRegex(ValueError,'不重叠'):
            registry.build_config(self.base,{'model_id':'ridge','train':['2018-01-01','2020-06-01']})
    def test_hist_csv_snapshot_excludes_future_and_has_unknown_row(self):
        import pandas as pd,numpy as np
        from ml_relations import prepare_relations
        with tempfile.TemporaryDirectory(dir=ROOT/'audits') as temp:
            p=Path(temp);csv=p/'relations.csv'
            pd.DataFrame([['2017-12-29','600000.SH','bank'],['2018-01-02','600036.SH','future']],
                columns=['date','instrument','concept']).to_csv(csv,index=False)
            cfg=registry.default_config(self.base,'hist');cfg['hist_relation']={'source':'csv','path':str(csv)}
            files=prepare_relations(cfg,p/'out')
            self.assertEqual(files['manifest']['snapshot_date'],'2017-12-29')
            self.assertEqual(json.loads(Path(files['index']).read_text()),{'SH600000':1})
            matrix=np.load(files['matrix'],allow_pickle=False)
            self.assertEqual(matrix.shape,(2,1));self.assertEqual(float(matrix[0].sum()),0.)
    def test_bad_profile_is_isolated_and_not_silently_published(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(registry,'PROFILES',Path(temp)):
            (Path(temp)/'ridge.yaml').write_text('[')
            self.assertEqual(registry.load_profile(self.base,'ridge')['ml_model_id'],'ridge')
    def test_rolling_uses_purged_trading_dates_for_processor_fit(self):
        from web import worker
        captured=[]
        def record(config,*args):
            captured.append(copy.deepcopy(config))
            return {'model_id':'ridge','recorder_id':'test-only'}
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            (folder/'request.json').write_text(json.dumps({'windows':2}))
            cfg=registry.default_config(self.base,'ridge')
            (folder/'workflow.yaml').write_text(yaml.safe_dump(cfg),encoding='utf-8')
            with patch('server.validate',lambda config:config),patch('ml_runner.run_workflow',record):
                worker.run('rolling',folder)
        self.assertEqual(len(captured),2)
        for config in captured:
            actual=config['task']['dataset']['kwargs']['segments']
            handler=config['task']['dataset']['kwargs']['handler']['kwargs']
            self.assertEqual(handler['fit_end_time'],actual['train'][1])
            self.assertEqual(config['port_analysis_config']['backtest']['end_time'],actual['test'][1])
        self.assertEqual(captured[1]['task']['dataset']['kwargs']['segments']['train'][1],'2020-12-25')

    def test_hist_loss_metric_and_cpu_scheduler_compatibility(self):
        import torch
        from types import SimpleNamespace
        from ml_pytorch_hist import HIST
        from ml_estimator import plateau_scheduler
        instance=SimpleNamespace(metric='loss',loss_fn=lambda p,y:((p-y)**2).mean())
        self.assertEqual(float(HIST.metric_fn(instance,torch.tensor([1.,3.]),torch.tensor([0.,2.]))),-1.)
        parameter=torch.nn.Parameter(torch.ones(1))
        self.assertIsNotNone(plateau_scheduler(torch.optim.SGD([parameter],lr=.1)))


if __name__=='__main__':unittest.main()
