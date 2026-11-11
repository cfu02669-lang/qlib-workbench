"""Regression for historical membership admission before task creation."""
import unittest
from server import build
from subdatabases import database

class SampleAdmissionTests(unittest.TestCase):
    def settings(self):
        return dict(model_id='ridge',provider_uri=database('bigquant')['provider'],market='csi500',
            train=['2018-01-02','2019-12-27'],valid=['2020-01-03','2020-12-28'],test=['2021-01-05','2021-06-30'])
    def test_incomplete_training_snapshot_is_rejected(self):
        with self.assertRaisesRegex(ValueError,'train区间.*2018-12-28'):
            build(self.settings())
    def test_incomplete_validation_snapshot_is_rejected(self):
        v=self.settings();v.update(train=['2017-02-01','2017-12-28'],valid=['2018-01-02','2019-12-27'],test=['2020-01-03','2020-12-28'])
        with self.assertRaisesRegex(ValueError,'valid区间.*2018-12-28'):
            build(v)
    def test_complete_all_three_intervals_pass(self):
        v=self.settings();v.update(market='csi300',train=['2018-01-02','2019-12-27'],valid=['2020-01-03','2020-12-28'],test=['2021-01-05','2021-12-31'])
        self.assertEqual(build(v)['market'],'csi300')

if __name__=='__main__':unittest.main()
