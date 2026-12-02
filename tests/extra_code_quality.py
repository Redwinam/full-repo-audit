import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.support import SCRIPT, m, complete_fixture



class QualityExtraTests:
    def test_legacy_gate_cannot_claim_new_quality_certification(self):
        self.ledger.pop('quality_contract_version')
        self.ledger.pop('quality_review')
        result = self.check()
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['quality_review']['status'], 'legacy_not_assessed')
        self.assertTrue(result['warnings'])

    def legacy_state(self):
        self.finding().pop('kind')
        self.ledger.pop('quality_contract_version')
        self.ledger.pop('quality_review')
        m['atomic_json'](self.state / 'ledger.json', self.ledger)
        m['atomic_json'](self.state / 'findings.json', self.findings)
        m['atomic_json'](self.state / 'coverage.json', {'status':'complete'})
        return {p.name:p.read_bytes() for p in self.state.iterdir() if p.is_file()}

    def test_upgrade_preserves_original_state_and_requires_new_review(self):
        original = self.legacy_state()
        result = m['upgrade_quality'](self.state)
        backup = Path(result['backup'])
        for name, content in original.items():
            self.assertEqual((backup / name).read_bytes(), content)
        new_ledger = json.loads((self.state / 'ledger.json').read_text())
        new_findings = json.loads((self.state / 'findings.json').read_text())
        self.assertEqual(new_ledger['snapshot'], self.ledger['snapshot'])
        self.assertEqual(new_ledger['units'], self.ledger['units'])
        self.assertEqual(new_findings['findings'][0]['id'], 'Q-001')
        self.assertEqual(new_findings['findings'][0]['status'], 'confirmed')
        self.assertEqual(new_findings['findings'][0]['kind'], 'unclassified')
        self.assertEqual(json.loads((self.state / 'coverage.json').read_text())['status'], 'in_progress')
        before = (self.state / 'ledger.json').read_bytes()
        self.assertEqual(m['upgrade_quality'](self.state)['status'], 'unchanged')
        self.assertEqual((self.state / 'ledger.json').read_bytes(), before)

    def test_upgrade_rolls_back_partial_write_failure(self):
        original = self.legacy_state()
        atomic = m['atomic_json']
        calls = 0
        def fail_second(path, value):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError('simulated write failure')
            return atomic(path, value)
        with mock.patch.dict(m['upgrade_quality'].__globals__, atomic_json=fail_second):
            with self.assertRaises(OSError):
                m['upgrade_quality'](self.state)
        for name, content in original.items():
            self.assertEqual((self.state / name).read_bytes(), content)

    def test_report_localization_preserves_auto_language_contract(self):
        self.ledger['config']['resolved_output_language'] = 'fr'
        self.assertEqual(self.cli_check().returncode, 2)
        labels = {k:f'FR {v}' for k,v in m['QUALITY_LABELS']['en'].items()}
        m['atomic_json'](self.state / 'quality-labels.json', {'language':'fr','labels':labels})
        self.assertEqual(self.cli_check().returncode, 0)
        self.assertTrue((self.state / 'code-quality.md').read_text().startswith('# FR '))

    def test_chinese_report_headings_and_narrative(self):
        self.ledger['config']['resolved_output_language'] = 'zh-CN'
        self.finding()['title'] = '重复维护同一状态机'
        self.assertEqual(self.cli_check().returncode, 0)
        report = (self.state / 'code-quality.md').read_text()
        self.assertIn('# 代码质量逐项报告', report)
        self.assertIn('重复维护同一状态机', report)
        self.assertIn('可选结构优化（不阻断发布）', report)

    def test_standalone_report_exposes_scope_and_all_three_counts(self):
        self.ledger['config']['runtime_audit'] = 'off'
        self.finding()
        self.assertEqual(self.cli_check().returncode, 0)
        report = (self.state / 'code-quality.md').read_text()
        catalog = json.loads((self.state / 'code-quality.json').read_text())
        self.assertIn('runtime_audit: `off`', report)
        self.assertIn('| Maintainability debt | 1 |', report)
        self.assertIn('| Optional structural improvements (non-blocking) | 0 |', report)
        self.assertTrue(any(x['id'] == 'discovery:runtime' for x in catalog['exclusions']))
        self.assertIn('discovery:runtime', report)

