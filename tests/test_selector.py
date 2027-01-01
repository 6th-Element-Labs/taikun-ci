import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('selector', Path(__file__).resolve().parents[1] / 'selector.py')
selector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(selector)


class SelectorTest(unittest.TestCase):
    def test_pinned_dependency_and_protected_lanes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            def git(*args):
                return subprocess.check_output(['git', '-C', tmp, *args], stderr=subprocess.DEVNULL).decode().strip()
            git('init'); git('config', 'user.email', 'test@example.invalid'); git('config', 'user.name', 'Synthetic')
            (path / 'shared.py').write_text('value = 1\n')
            (path / 'test.py').write_text('from shared import value\n')
            git('add', '.'); git('commit', '-m', 'base'); base = git('rev-parse', 'HEAD')
            (path / 'shared.py').write_text('value = 2\n')
            git('add', '.'); git('commit', '-m', 'change'); head = git('rev-parse', 'HEAD')
            contract = {'lanes': {'a': {'dependencies': ['shared.py'], 'test_files': ['test.py']}, 'b': {'mandatory': True}, 'c': {}}}
            evidence = selector.collect(path, base, head, contract)
            self.assertIn('from shared import value', evidence['context']['test.py'])
            self.assertIn('+value = 2', evidence['diff'])
            baseline = selector.decide(evidence)
            self.assertEqual(baseline['deterministic_lanes'], ['a', 'b'])
            self.assertIsNone(baseline['model_lanes'])
            result = selector.decide(evidence, {'lanes': ['c']})
            self.assertEqual(result['policy_lanes'], ['a', 'b', 'c'])
            self.assertEqual(selector.decide(evidence, {'lanes': ['unknown']})['enforced_lanes'], ['a', 'b', 'c'])
            contract['lanes']['a']['dependencies'] = ['unrelated']
            full = selector.collect(path, base, head, contract)
            self.assertEqual(full['required'], ['a', 'b', 'c'])
            self.assertIsNone(selector.recommend(full)['model_lanes'])

    def test_replay_never_counts_skipped_failures_as_real_savings(self):
        observation = {'id': '1', 'repository': 'example/private', 'head': 'h', 'base': 'b', 'billable': {}, 'jobs': [
            {'lane': 'a', 'cost_micros': 100, 'conclusion': 'success'}, {'lane': 'b', 'cost_micros': 200, 'conclusion': 'failure'}]}
        result = selector.replay([observation], {'1': {'head': 'h', 'base': 'b', 'policy_lanes': ['a']}})[0]
        self.assertEqual(result['missed_failures'], ['b'])
        self.assertEqual(result['eligible_omitted_micros'], 200)
        self.assertEqual(result['realized_savings_micros'], 0)
        self.assertEqual(selector.replay([observation], {'1': {'head': 'stale', 'base': 'b', 'policy_lanes': ['a']}})[0]['eligible_omitted_micros'], 0)
