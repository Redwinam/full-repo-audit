import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import m


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / 'repo'
        self.root.mkdir()
        self.state = self.base / 'state'
        self.state.mkdir()

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.root), *args], check=True,
                              capture_output=True)

    def test_atomic_write_failure_keeps_original_and_cleans_temp(self):
        path = self.state / 'ledger.json'
        path.write_text('{"old": true}')
        with mock.patch('os.replace', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                m['atomic_json'](path, {'new': True})
        self.assertEqual(json.loads(path.read_text()), {'old': True})
        self.assertEqual(list(self.state.iterdir()), [path])

    def test_binary_file_is_hashed_without_decoding(self):
        (self.root / 'binary.dat').write_bytes(b'\xff\x00\xfe')
        files = m['snapshot'](self.root, self.state)['files']
        self.assertTrue(files['binary.dat'].startswith('file:'))

    def test_nested_traversal_and_symlink_parent_cannot_escape(self):
        outside = self.base / 'outside'
        outside.mkdir()
        (outside / 'secret').write_text('secret')
        (self.root / 'link').symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            m['snapshot'](self.root, self.state, ['safe/../../outside/secret'])
        files = m['snapshot'](self.root, self.state, ['link/secret'])['files']
        self.assertEqual(files['link/secret'], 'symlink-parent-boundary')

    def test_empty_git_repository_and_submodule_boundary(self):
        self.git('init', '--quiet')
        self.assertIsNone(m['snapshot'](self.root, self.state)['head'])
        (self.root / 'sub').mkdir()
        (self.root / 'sub' / 'private').write_text('not part of parent')
        self.git('update-index', '--add', '--cacheinfo',
                 '160000,' + 'a' * 40 + ',sub')
        files = m['snapshot'](self.root, self.state)['files']
        self.assertEqual(files['sub'], 'directory-boundary:review-as-separate-root')
        self.assertNotIn('sub/private', files)

    def test_non_utf8_batch_evidence_does_not_crash(self):
        from tests.support import complete_fixture
        (self.root / 'app.py').write_text('answer = 42\n')
        from argparse import Namespace
        state = self.base / 'audit'
        m['initialize'](Namespace(root=self.root, state_dir=state,
                                  output_language='en', runtime='auto'))
        ledger = json.loads((state / 'ledger.json').read_text())
        complete_fixture(ledger)
        (state / 'batches' / 'B001.md').write_bytes(b'\xff\xfe')
        ledger['units'][0]['checks']['classification']['evidence'] = ['batches/B001.md#result']
        result = m['validate'](ledger, {'schema_version': 1, 'findings': []},
                               m['snapshot'](self.root, state), state)
        self.assertEqual(result['status'], 'in_progress')
        self.assertTrue(any('cited batch file does not exist' in e for e in result['errors']))

    def test_handwritten_python_files_fit_limit(self):
        root = Path(__file__).resolve().parents[1]
        paths = [*root.joinpath('skills').rglob('*.py'), *root.joinpath('tools').rglob('*.py'),
                 *root.joinpath('tests').rglob('*.py')]
        oversized = {str(p.relative_to(root)): len(p.read_bytes().splitlines()) for p in paths
                     if len(p.read_bytes().splitlines()) > 190}
        self.assertEqual(oversized, {})


if __name__ == '__main__':
    unittest.main()
