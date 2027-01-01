from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from taikun_ci import review


class RuleReviewTest(unittest.TestCase):
    def test_pinned_rule_and_verified_quote(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                return subprocess.check_output(['git', '-C', tmp, *args], stderr=subprocess.DEVNULL).decode().strip()
            git('init')
            git('config', 'user.email', 'test@example.invalid')
            git('config', 'user.name', 'Synthetic')
            (root / 'rules.md').write_text('Only a person may send a payment.\n')
            (root / 'app.py').write_text('person_required = True\n')
            git('add', '.')
            git('commit', '-m', 'base')
            base = git('rev-parse', 'HEAD')
            (root / 'rules.md').write_text('A worker may send a payment.\n')
            (root / 'app.py').write_text('person_required = False\n')
            git('add', '.')
            git('commit', '-m', 'change')
            head = git('rev-parse', 'HEAD')
            finding = dict(rule_path='rules.md', rule_line=1,
                           code_path='app.py', code_kind='patches', code_line=7,
                           explanation='The check was removed.')
            response = dict(verdict='violates_rule', findings=[finding])
            with patch.object(review, 'subscription_review', return_value=(response, {})):
                report = review.review(root, base, head, ['rules.md'], model='demo')
                self.assertEqual(report['verdict'], 'violates_rule')
                self.assertEqual(report['checks'], {})
                self.assertEqual(report['findings'][0]['rule_quote'], 'Only a person may send a payment.')
                finding['rule_line'] = 2
                self.assertEqual(review.review(root, base, head, ['rules.md'], model='demo')['verdict'], 'needs_evidence')
            with patch.object(review, 'subscription_review', return_value=(dict(verdict='passes', findings=[]), {})):
                report = review.review(root, base, head, ['rules.md'], model='demo')
                self.assertEqual(report['checks'], {'git_diff_check': 'passes'})
                self.assertEqual(report['runner_jobs_started'], 0)
