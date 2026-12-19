# -*- coding: utf-8 -*-
"""迭代四成员C：E1-E8 汇总/四对一致性核验工具单测。"""

import json
import os
import tempfile
import unittest

import _paths  # noqa: F401

from harness import iter4_report as R  # noqa: E402


class TestIter4ConsistencyCompare(unittest.TestCase):

    def test_numeric_tolerance_and_discrete_exact(self):
        left = {
            'status': 'SUCCESS',
            'selected_k': 2,
            'metrics': {'silhouette': 0.2813852283618403},
            'experiment_run_id': 'run-a',
            'report_uri': 'reports/a/report.json',
            'generated_at': '2026-12-18T01:00:00Z',
            'elapsed_ms': 100,
        }
        right = {
            'status': 'SUCCESS',
            'selected_k': 2,
            'metrics': {'silhouette': 0.2813852283618403 + 1e-16},
            'experiment_run_id': 'run-b',
            'report_uri': 'reports/b/report.json',
            'generated_at': '2026-12-18T02:00:00Z',
            'elapsed_ms': 200,
        }
        st = R.compare_json_values(left, right)
        self.assertTrue(st['match'], st)
        self.assertEqual(st['non_numeric_mismatches'], 0)
        self.assertEqual(st['numeric_mismatches'], 0)
        self.assertLessEqual(st['max_abs_diff'], 1e-12)

    def test_numeric_beyond_tolerance_fails(self):
        st = R.compare_json_values({'x': 1.0}, {'x': 1.0 + 1e-9})
        self.assertFalse(st['match'])
        self.assertEqual(st['numeric_mismatches'], 1)

    def test_discrete_or_structure_mismatch_fails(self):
        self.assertFalse(R.compare_json_values(
            {'selected_k': 2}, {'selected_k': 3})['match'])
        self.assertFalse(R.compare_json_values(
            {'status': 'SUCCESS'}, {'status': 'FAILED'})['match'])
        self.assertFalse(R.compare_json_values(
            {'a': [1, 2]}, {'a': [1, 2, 3]})['match'])

    def test_compare_run_directories_ignores_artifacts_and_volatile(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for run, elapsed in (('left', 100), ('right', 250)):
            base = os.path.join(tmp.name, run)
            tool_dir = os.path.join(base, 'evaluate_kmeans_for_genre', 'Action')
            os.makedirs(tool_dir)
            report = {
                'status': 'SUCCESS', 'genre': 'Action',
                'experiment_run_id': run,
                'report_uri': 'reports/%s/report.json' % run,
                'generated_at': '2026-12-18T00:00:00Z',
                'metrics': {'elapsed_ms': elapsed, 'selected_k': 2,
                            'silhouette': 0.3},
            }
            with open(os.path.join(tool_dir, 'report.json'), 'w',
                      encoding='utf-8') as f:
                json.dump(report, f)
            art = os.path.join(base, 'artifacts', 'E5')
            os.makedirs(art)
            with open(os.path.join(art, 'result.json'), 'w',
                      encoding='utf-8') as f:
                json.dump({'run_id': run, 'status': 'SUCCESS'}, f)
        cmp = R.compare_run_directories(
            os.path.join(tmp.name, 'left'), os.path.join(tmp.name, 'right'))
        self.assertTrue(cmp['match'], cmp)
        self.assertEqual(cmp['compared_file_count'], 1)
        self.assertLessEqual(cmp['max_abs_diff'], 1e-12)


if __name__ == '__main__':
    unittest.main()
