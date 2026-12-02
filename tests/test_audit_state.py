from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.support import SCRIPT, m, complete_fixture

from tests.extra_audit_state import AuditExtraTests


class AuditStateTests(AuditExtraTests, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / 'repo'
        self.state = self.base / 'state'
        self.root.mkdir()
        (self.root / 'app.py').write_text('answer = 42\n')
        subprocess.run([sys.executable, str(SCRIPT), 'init', '--root', str(self.root), '--state-dir', str(self.state)], check=True, capture_output=True)
        self.ledger = json.loads((self.state / 'ledger.json').read_text())
        self.findings = {'schema_version': 1, 'findings': []}

    def tearDown(self):
        self.tmp.cleanup()

    def review(self, u):
        for c in u['checks'].values():
            c.update(status='reviewed', evidence=['app.py:1; inspected concrete behavior in test fixture'])

    def completed(self):
        complete_fixture(self.ledger)

    def check(self):
        return m['validate'](self.ledger, self.findings, m['snapshot'](self.root, self.state))

    def test_snapshot_records_circular_directory_links_without_traversal(self):
        (self.root / 'loop').symlink_to(self.root, target_is_directory=True)
        (self.root / 'self').symlink_to('self')
        files = m['snapshot'](self.root, self.state)['files']
        self.assertEqual(set(files), {'app.py', 'loop', 'self'})
        self.assertTrue(files['loop'].startswith('symlink:'))
        self.assertTrue(files['self'].startswith('symlink:'))

    def test_concurrent_cli_updates_keep_all_findings(self):
        def apply(index):
            return subprocess.run(
                [sys.executable, str(SCRIPT), 'apply', '--state-dir', str(self.state)],
                input=json.dumps({'op': 'finding', 'id': str(index)}),
                capture_output=True, text=True, check=True, timeout=10,
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(apply, range(16)))
        findings = json.loads((self.state / 'findings.json').read_text())['findings']
        self.assertEqual({row['id'] for row in findings}, set(map(str, range(16))))

    def test_init_is_not_complete(self):
        self.assertEqual(self.check()['status'], 'in_progress')

    def test_auto_language_has_standalone_fallback(self):
        self.assertEqual(self.ledger['config']['output_language'], 'auto')
        self.assertEqual(self.ledger['config']['resolved_output_language'], 'en')

    def test_language_resolution_preserves_preferences(self):
        resolve = m['resolve_output_language']
        for language in ('zh-CN', 'en', 'ja', 'pt-BR', 'fr'):
            with self.subTest(language=language):
                self.assertEqual(resolve('auto', language), ('auto', language))
                self.assertEqual(resolve(language, 'en'), (language, language))

    def test_auto_language_cli_persists_resolution(self):
        state = self.base / 'chinese-audit'
        result = subprocess.run([sys.executable, str(SCRIPT), 'init', '--root', str(self.root),
                                 '--state-dir', str(state), '--resolved-output-language', 'zh-CN'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads((state / 'ledger.json').read_text())['config']
        self.assertEqual(config['output_language'], 'auto')
        self.assertEqual(config['resolved_output_language'], 'zh-CN')
        self.assertIn('审查续审位置', (state / 'resume.md').read_text())

    def test_old_explicit_language_ledger_remains_valid(self):
        self.completed()
        self.ledger['config']['output_language'] = 'zh-CN'
        self.ledger['config'].pop('resolved_output_language')
        self.assertEqual(self.check()['status'], 'complete')

    def test_missing_language_resolution_blocks_completion(self):
        self.completed()
        self.ledger['config'].pop('resolved_output_language')
        self.assertEqual(self.check()['status'], 'in_progress')

    def test_explicit_language_cannot_conflict_with_saved_resolution(self):
        self.completed()
        self.ledger['config']['output_language'] = 'zh-CN'
        self.assertEqual(self.check()['status'], 'in_progress')

    def test_language_resolution_rejects_empty_or_recursive_auto(self):
        for policy, hint in [('', None), ('auto', ''), ('auto', 'auto')]:
            with self.subTest(policy=policy, hint=hint):
                with self.assertRaises(ValueError):
                    m['resolve_output_language'](policy, hint)

    def test_empty_inventory_cannot_claim_completion(self):
        (self.root / 'app.py').unlink()
        self.ledger['snapshot'] = m['snapshot'](self.root, self.state)
        self.ledger['units'] = []
        for surface in self.ledger['surfaces'].values():
            surface.update(status='not_applicable', reason='Empty directory', evidence=['No files or registrations present'])
        result = self.check()
        self.assertEqual(result['status'], 'in_progress')
        self.assertTrue(any('no units' in error for error in result['errors']))

    def test_full_coverage(self):
        self.completed()
        result = self.check()
        self.assertEqual(result['status'], 'complete', result['errors'])
        self.assertEqual(result['surfaces']['module']['reviewed_coverage'], 100)
        self.assertEqual(result['quality_approval'], 'not_implied')

    def test_shared_semantic_evidence_is_reported_without_false_failure(self):
        self.completed()
        another = m['unit']('module', 'another', ['app.py'])
        self.review(another)
        self.ledger['units'].append(another)
        self.ledger['quality_review']['structure']['unit_ids'].append(another['id'])
        result = self.check()
        self.assertEqual(result['status'], 'complete')
        self.assertTrue(result['evidence_reuse'])
        self.assertEqual(result['evidence_reuse'][0]['unit_count'], 3)
        self.assertFalse(any(ref.startswith('file:') for group in result['evidence_reuse'] for ref in group['sample_checks']))

    def test_distinct_anchored_evidence_has_no_reuse_diagnostic(self):
        self.completed()
        for u in self.ledger['units']:
            for name, check in u['checks'].items():
                check['evidence'] = [f'batches/B001.md#{u["id"]}-{name}; concrete observation']
        self.assertEqual(self.check()['evidence_reuse'], [])

    def test_unreviewable_never_inflates_reviewed(self):
        self.completed()
        c = self.ledger['units'][1]['checks']['contracts']
        c.update(status='unreviewable', reason='Unavailable fixture boundary', impact='Contract unknown', unblock='Supply contract')
        result = self.check()
        self.assertEqual(result['status'], 'complete_with_limitations')
        self.assertLess(result['surfaces']['module']['reviewed_coverage'], 100)
        self.assertEqual(result['surfaces']['module']['accounted_coverage'], 100)

    def test_unreviewable_requires_unblock(self):
        self.completed()
        self.ledger['units'][1]['checks']['contracts'].update(status='unreviewable', reason='Unavailable', impact='Unknown')
        self.assertEqual(self.check()['status'], 'in_progress')

    def test_large_denominator_does_not_round_up(self):
        self.completed()
        checks = self.ledger['units'][1]['checks']
        for n in range(20000):
            checks[str(n)] = {'status':'reviewed','evidence':['Fixture boundary inspected']}
        checks['contracts'].update(status='unreviewable',reason='Unavailable',impact='Unknown',unblock='Supply boundary')
        result = self.check()
        self.assertEqual(result['status'],'complete_with_limitations')
        self.assertLess(result['surfaces']['module']['reviewed_coverage'],100)

    def test_unknown_denominator(self):
        self.completed()
        self.ledger['surfaces']['api'].update(status='unreviewable', reason='Registry unavailable', impact='API count unknown', unblock='Supply registry')
        result = self.check()
        self.assertEqual(result['status'], 'complete_with_limitations')
        self.assertEqual(result['surfaces']['api']['reviewed_coverage'], 'unknown')
        self.assertEqual(result['surfaces']['api']['accounted_coverage'], 'unknown')

    def test_stale_or_pending_blocks(self):
        self.completed()
        for status in ('stale', 'pending', 'in_progress'):
            self.ledger['units'][1]['checks']['contracts']['status'] = status
            self.assertEqual(self.check()['status'], 'in_progress')


if __name__ == '__main__':
    unittest.main()
