import unittest
import numpy as np
from strategies.dual_ma import DualMAStrategy, crossover

class DualMATest(unittest.TestCase):
    def test_crosses(self):
        self.assertEqual(crossover([10]*20+[11]), 1)
        self.assertEqual(crossover([10]*20+[9]), -1)
    def test_no_repeated_buy(self):
        self.assertEqual(crossover([10]*19+[11,11]), 0)
        self.assertEqual(crossover([10]*21), 0)
    def test_invalid_or_insufficient_data(self):
        for prices in ([10]*20, [10]*20+[np.nan], [10]*20+[0]):
            self.assertEqual(crossover(prices), 0)
    def test_invalid_windows(self):
        with self.assertRaises(ValueError):
            crossover([10]*21, 20, 5)
    def test_reuse_resets_state(self):
        strategy=DualMAStrategy()
        strategy._target_long=True
        strategy.signal_log.append({})
        strategy.reset()
        self.assertIsNone(strategy._target_long)
        self.assertEqual(strategy.signal_log, [])

if __name__ == '__main__': unittest.main()
