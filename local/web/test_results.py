import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import server

class StandaloneResultsTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.patch=patch.object(server,'ROOT',self.root);self.patch.start()
        self.name='dual_ma_20261103_035939_863505'
        self.folder=self.root/'results'/self.name;self.folder.mkdir(parents=True)
        (self.folder/'summary.json').write_text(json.dumps({'stock':'SZ000001','short_days':5,'long_days':20,'days':59,'net_return':-0.1134,'settings':{'start':'2018-01-01','end':'2018-03-30'}}))
        (self.folder/'report.csv').write_text('datetime,return,cost\n2018-01-02,0,0\n')
    def tearDown(self):
        self.patch.stop();self.temp.cleanup()
    def test_completed_run_is_discovered(self):
        run=server.runs()[0]
        self.assertEqual(run['id'],'local:'+self.name)
        self.assertEqual(run['status'],3)
        self.assertEqual(run['metrics']['days'],59)
        self.assertIn('2018-03-30',run['period'])
        self.assertIn('report.csv',run['artifacts'])
    def test_path_resolves_to_actual_output(self):
        self.assertEqual(server.runpath('local:'+self.name),self.folder.resolve())
    def test_custom_strategy_label_has_no_ma_suffix(self):
        path=self.folder/'summary.json';summary=json.loads(path.read_text())
        summary.update(strategy_kind='custom',strategy_name='自定义策略')
        path.write_text(json.dumps(summary))
        self.assertEqual(server.runs()[0]['label'],'自定义策略 · SZ000001')
    def test_incomplete_run_is_not_published(self):
        (self.folder/'report.csv').unlink()
        self.assertEqual(server.runs(),[])
    def test_undefined_risk_metrics_do_not_hide_completed_run(self):
        (self.folder/'risk.csv').write_text(',risk\nmean,0\nstd,0\ninformation_ratio,\nmax_drawdown,0\n')
        self.assertEqual(len(server.runs()),1)
    def test_malformed_summary_does_not_break_listing(self):
        (self.folder/'summary.json').write_text('{')
        self.assertEqual(server.runs(),[])
    def test_traversal_rejected(self):
        with self.assertRaises(ValueError):server.runpath('local:../../workflow.yaml')
    def test_bad_ml_metadata_does_not_hide_standalone_results(self):
        directory=self.root/'mlruns/experiment/broken';directory.mkdir(parents=True)
        (directory/'meta.yaml').write_text('[')
        self.assertEqual(server.runs()[0]['id'],'local:'+self.name)
    def test_wrong_json_shape_does_not_break_listing(self):
        (self.folder/'summary.json').write_text('[]')
        self.assertEqual(server.runs(),[])
    def test_wrong_ml_timestamp_does_not_break_result_sorting(self):
        directory=self.root/'mlruns/experiment/broken';directory.mkdir(parents=True)
        (directory/'meta.yaml').write_text('start_time: invalid\nstatus: 3\n')
        self.assertEqual(server.runs()[0]['id'],'local:'+self.name)

if __name__=='__main__':unittest.main()
