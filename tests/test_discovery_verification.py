from pathlib import Path
import subprocess
import tempfile
import unittest
from taikun_ci import review, verification


class DiscoveryVerificationTest(unittest.TestCase):
    def test_pinned_discovery_and_disposable_predicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                return subprocess.check_output(['git', '-C', tmp, *args], stderr=subprocess.DEVNULL).decode().strip()
            git('init')
            git('config', 'user.email', 'test@example.invalid')
            git('config', 'user.name', 'Synthetic')
            (root / 'rules.md').write_text('Invoice records stay intact.\nThe workspace must be ready before redirect.\n')
            (root / 'signup.ts').write_text('export function redirectWorkspace() { return true; }\n')
            (root / 'caller.ts').write_text('import { redirectWorkspace } from "./signup";\nredirectWorkspace();\n')
            git('add', '.')
            git('commit', '-m', 'base')
            base = git('rev-parse', 'HEAD')
            (root / 'signup.ts').write_text('export function redirectWorkspace() { return false; }\n')
            git('add', '.')
            git('commit', '-m', 'head')
            head = git('rev-parse', 'HEAD')
            evidence = review.collect(root, base, head, ['rules.md'], auto_context=True)
            self.assertTrue(any('workspace' in excerpt for excerpt in evidence['rules'].values()))
            self.assertTrue(any(path.startswith('caller.ts:') for path in evidence['source']))
            self.assertTrue(evidence['discovery']['context'])
            plan = {'rule': 'rules.md:2-2', 'rule_text': 'The workspace must be ready before redirect.',
                    'source': 'signup.ts:1-1', 'predicate': 'contains', 'value': 'return true'}
            checked = verification.verify_once(root, base, head, plan)
            self.assertFalse(checked['condition_satisfied'])
            self.assertFalse(checked['runtime_behavior_verified'])
            self.assertEqual(checked['runner_jobs_started'], 0)
            self.assertEqual(git('status', '--porcelain'), '')
            self.assertTrue(verification.verify_once(root, base, base, plan)['condition_satisfied'])
            plan['rule_text'] = 'invented rule'
            with self.assertRaises(ValueError):
                verification.verify_once(root, base, head, plan)
