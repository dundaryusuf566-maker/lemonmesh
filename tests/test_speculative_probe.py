from pathlib import Path
import runpy
import unittest

probe = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts' / 'speculative-probe.py'))


class SpeculativeMetricsTests(unittest.TestCase):
    def text(self, values):
        return '\n'.join(f'{name} {value}' for name, value in zip(probe['COUNTERS'].values(), values))

    def test_real_zero_counters_are_valid(self):
        result = probe['parse_metrics'](self.text([0, 0, 0]))
        self.assertEqual(result, {'drafted': 0, 'accepted': 0, 'verification_steps': 0})

    def test_missing_counters_are_not_assumed_zero(self):
        with self.assertRaises(ValueError):
            probe['parse_metrics']('# no speculation metrics\nllamacpp:tokens_predicted_total 96')

    def test_invalid_counters_rejected(self):
        for value in ('NaN', 'Inf', '-1'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                probe['parse_metrics'](self.text([value, 0, 0]))


if __name__ == '__main__':
    unittest.main()
