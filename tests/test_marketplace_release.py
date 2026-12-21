"""Synthetic release fixtures; no personal incidents or consumer configuration."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


def load(name, filename):
    loader = importlib.machinery.SourceFileLoader(name, str(Path(__file__).resolve().parents[1] / 'bin' / filename))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


m = load('publication_marketplace', 'check-marketplace')
r = load('publication_release', 'marketplace-release')

# Runs the real gate command line, replacing only the GitHub-backed check with one that records its inputs.
GATE = """#!{python}
import importlib.machinery, importlib.util, json, pathlib, sys
loader = importlib.machinery.SourceFileLoader('gate', {script!r})
gate = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(gate)
def record(repo, issue, sha, artifact, actor, root):
    pathlib.Path({log!r}).write_text(json.dumps([repo, issue, sha, artifact, actor, str(root.resolve())]))
    return {{'candidate': {{'sha': sha, 'artifact': artifact}}, 'acceptance': {acceptance!r}}}
gate.gate = record
sys.exit(gate.main())
"""


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git('init', '-q')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.git('config', 'commit.gpgsign', 'false')
        self.target = {'format': 'claude-plugin', 'path': 'plugins/sample', 'acceptance': 'docs/acceptance/sample.md'}
        self.manifest = {'name': 'sample', 'description': 'Synthetic package', 'version': '1.0.0'}
        self.catalog = {'schema': 1, 'name': 'quickstop', 'display_name': 'Quickstop', 'description': 'Synthetic marketplace', 'plugins': [{'name': 'sample', 'description': 'Synthetic package', 'category': 'Productivity', 'targets': {'claude-code': self.target}}]}
        self.write('catalog.json', self.catalog)
        self.write('plugins/sample/.claude-plugin/plugin.json', self.manifest)
        self.write('plugins/sample/README.md', 'Synthetic package')
        self.write('docs/acceptance/sample.md', 'Synthetic acceptance procedure')
        self.write('releases.json', {'schema': 1, 'releases': []})
        self.commit()
        self.sha = self.git('rev-parse', 'HEAD').strip()
        self.record = {'name': 'sample', 'harness': 'claude-code', 'commit': self.sha, 'sha256': m.package_digest(self.root, self.target['path'], self.sha), 'target': self.target, 'manifest': self.manifest, 'provenance': {'kind': 'sdlc-accepted', 'issue': 7, 'artifact': 'sha256:' + 'a' * 64, 'acceptance': 'https://github.com/acoz-labs/quickstop/issues/7#issuecomment-123'}}

    def write(self, path, data):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data) if isinstance(data, dict) else data)

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.root), *args], check=True, capture_output=True, text=True).stdout

    def commit(self):
        self.git('add', '.')
        self.git('commit', '-qm', 'Synthetic fixture')

    def publish(self):
        self.write('releases.json', {'schema': 1, 'releases': [self.record]})
        m.validate(self.root, write=True)
        return json.loads((self.root / '.claude-plugin/marketplace.json').read_text())['plugins']

    def test_candidate_is_not_advertised(self):
        m.validate(self.root, write=True)
        self.assertEqual(json.loads((self.root / '.claude-plugin/marketplace.json').read_text())['plugins'], [])

    def test_pin_and_candidate_changes_preserve_accepted_bytes(self):
        plugins = self.publish()
        self.assertEqual(plugins[0]['source']['sha'], self.sha)
        self.write('plugins/sample/README.md', 'Unaccepted rewrite')
        newer = dict(self.manifest, version='2.0.0')
        self.write('plugins/sample/.claude-plugin/plugin.json', newer)
        self.assertEqual(self.publish(), plugins)
        self.assertEqual(self.publish()[0]['version'], '1.0.0')

    def test_digest_includes_names_modes_and_binary_content(self):
        original = m.package_digest(self.root, self.target['path'])
        self.assertEqual(original, self.record['sha256'])
        (self.root / 'plugins/sample/data.bin').write_bytes(bytes(range(256)))
        digest = m.package_digest(self.root, self.target['path'])
        self.assertNotEqual(original, digest)
        (self.root / 'plugins/sample/data.bin').chmod(0o755)
        self.assertNotEqual(digest, m.package_digest(self.root, self.target['path']))

    def test_verify_package_path_ignores_bytecode_cache(self):
        self.write('plugins/sample/scripts/__pycache__/tool.cpython-311.pyc', 'cache')
        self.write('plugins/sample/stray.pyc', 'cache')
        result = subprocess.run([str(Path(__file__).resolve().parents[1] / 'bin/marketplace-release'), '--root', str(self.root), 'verify-package', '--path', self.target['path'], '--sha256', self.record['sha256']], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(m.package_digest(self.root, self.target['path']), self.record['sha256'])

    def test_tampered_digest_refused(self):
        self.record['sha256'] = 'b' * 64
        with self.assertRaisesRegex(m.Invalid, 'digest mismatch'):
            self.publish()

    def test_unaccepted_record_refused(self):
        self.record['provenance']['kind'] = 'rejected'
        with self.assertRaisesRegex(m.Invalid, 'independent acceptance'):
            self.publish()

    def test_published_provenance_cannot_be_edited(self):
        self.publish()
        self.commit()
        self.record['provenance']['acceptance'] = 'https://github.com/acoz-labs/quickstop/issues/7#issuecomment-124'
        with self.assertRaisesRegex(m.Invalid, 'provenance differs from the published record'):
            self.publish()
        self.git('rm', '-qf', 'releases.json')
        self.commit()  # history that deleted the lock still remembers the published provenance
        with self.assertRaisesRegex(m.Invalid, 'provenance differs from the published record'):
            self.publish()
        self.record['provenance']['acceptance'] = 'https://github.com/acoz-labs/quickstop/issues/7#issuecomment-123'
        self.publish()

    def test_published_provenance_cannot_move_to_another_commit_or_version(self):
        self.publish()
        self.commit()
        self.write('docs/unrelated.md', 'A later commit with the same package bytes')
        self.commit()
        later = self.git('rev-parse', 'HEAD').strip()
        self.assertEqual(m.package_digest(self.root, self.target['path'], later), self.record['sha256'])
        self.record['commit'] = later  # same version and digest under a new commit
        self.publish()  # a pointer move that keeps the provenance is fine
        self.record['provenance']['acceptance'] = 'https://github.com/acoz-labs/quickstop/issues/7#issuecomment-1'
        with self.assertRaisesRegex(m.Invalid, 'provenance differs from the published record for version 1.0.0'):
            self.publish()
        # New bytes under the published version keep the old version's provenance too.
        self.git('checkout', '--', '.')  # the refused lock stays out of history
        self.write('plugins/sample/README.md', 'Changed bytes, same version')
        self.commit()
        self.record['commit'] = self.git('rev-parse', 'HEAD').strip()
        self.record['sha256'] = m.package_digest(self.root, self.target['path'], self.record['commit'])
        with self.assertRaisesRegex(m.Invalid, 'provenance differs from the published record for version 1.0.0'):
            self.publish()

    def forge(self):
        """A lock with the published record's acceptance link changed."""
        forged = json.loads(json.dumps(self.record))
        forged['provenance']['acceptance'] = 'https://github.com/acoz-labs/quickstop/issues/7#issuecomment-1'
        return {'schema': 1, 'releases': [forged]}

    def test_merge_cannot_hide_the_published_provenance(self):
        # Review round 2 (M3): a backdated side branch merged with its lock; path-limited log drops the publication.
        self.git('branch', 'side')
        self.publish()
        self.commit()
        published = self.git('rev-parse', 'HEAD').strip()
        self.git('checkout', '-q', 'side')
        self.write('releases.json', self.forge())
        self.git('add', 'releases.json')
        self.git('commit', '-qm', 'forged', '--date', '2020-01-01T00:00:00Z')
        self.git('checkout', '-q', '-')
        self.git('merge', '-q', '--no-commit', '-s', 'ours', 'side')
        self.git('checkout', 'side', '--', 'releases.json')
        self.git('commit', '-qm', 'merge side')
        self.assertNotIn(published, self.git('log', '--format=%H', '--', 'releases.json'))  # simplification hid it
        with self.assertRaisesRegex(m.Invalid, 'history gives commit .* more than one provenance'):
            m.validate(self.root, write=True)

    def test_renamed_or_re_added_lock_keeps_the_published_provenance(self):
        self.publish()
        self.commit()
        self.git('mv', 'releases.json', 'releases-old.json')
        self.commit()
        self.write('releases.json', self.forge())
        self.commit()
        with self.assertRaisesRegex(m.Invalid, 'more than one provenance'):
            m.validate(self.root, write=True)

    def test_shallow_clone_and_grafts_are_refused(self):
        self.publish()
        self.commit()
        clone = self.root / 'shallow'
        subprocess.run(['git', 'clone', '-q', '--depth', '1', self.root.as_uri(), str(clone)], check=True, capture_output=True)
        with self.assertRaisesRegex(m.Invalid, 'needs full history'):
            m.validate(clone)
        shutil.rmtree(clone)
        grafts = self.root / '.git/info/grafts'
        grafts.parent.mkdir(exist_ok=True)
        grafts.write_text(self.git('rev-parse', 'HEAD'))
        with self.assertRaisesRegex(m.Invalid, 'grafts'):
            m.validate(self.root)

    def test_replace_refs_cannot_rewrite_the_published_lock(self):
        self.publish()
        self.commit()
        published = self.git('rev-parse', 'HEAD').strip()
        self.write('releases.json', self.forge())
        self.git('add', 'releases.json')
        forged_tree = self.git('write-tree').strip()
        forged = self.git('commit-tree', forged_tree, '-p', published + '~1', '-m', 'forged').strip()
        self.git('replace', published, forged)
        with self.assertRaisesRegex(m.Invalid, 'provenance differs from the published record'):
            m.validate(self.root, write=True)

    def test_legacy_exception_cannot_accept_new_plugin(self):
        self.record['provenance'] = {'kind': 'legacy-preserved'}
        with self.assertRaisesRegex(m.Invalid, 'only preserves'):
            self.publish()

    def test_missing_lock_fails_closed(self):
        (self.root / 'releases.json').unlink()
        with self.assertRaises(m.Invalid):
            m.validate(self.root, write=True)

    def test_rejected_gate_never_changes_lock(self):
        before = (self.root / 'releases.json').read_bytes()
        failure = subprocess.CompletedProcess([], 1, '', 'No independent acceptance')
        with patch.object(r.subprocess, 'run', return_value=failure):
            with self.assertRaisesRegex(r.m.Invalid, 'gate rejected'):
                r.promote(self.root, 'sample', 'claude-code', self.sha, 7, 'sha256:' + 'a' * 64, 'fixture-maintainer')
        self.assertEqual((self.root / 'releases.json').read_bytes(), before)

    def test_restore_previous_pointer(self):
        previous = self.publish()
        old = json.loads(json.dumps(self.record))
        self.write('plugins/sample/README.md', 'Second synthetic version')
        self.manifest['version'] = '1.1.0'
        self.write('plugins/sample/.claude-plugin/plugin.json', self.manifest)
        self.commit()
        self.record['commit'] = self.git('rev-parse', 'HEAD').strip()
        self.record['sha256'] = m.package_digest(self.root, self.target['path'], self.record['commit'])
        self.assertNotEqual(self.publish(), previous)
        self.record = old
        self.assertEqual(self.publish(), previous)

    def test_successful_gate_prepares_exact_pin_and_retry_is_idempotent(self):
        actual_run = subprocess.run
        evidence = {'candidate': {'sha': self.sha, 'artifact': 'sha256:' + 'a' * 64}, 'acceptance': self.record['provenance']['acceptance']}
        def run(args, **kwargs):
            if str(args[0]).endswith('/sdlc-release'):
                return subprocess.CompletedProcess(args, 0, json.dumps(evidence), '')
            return actual_run(args, **kwargs)
        with patch.object(r.subprocess, 'run', side_effect=run):
            r.promote(self.root, 'sample', 'claude-code', self.sha, 7, 'sha256:' + 'a' * 64, 'fixture-maintainer')
            before = (self.root / 'releases.json').read_bytes()
            (self.root / '.claude-plugin/marketplace.json').write_text('interrupted projection')
            r.promote(self.root, 'sample', 'claude-code', self.sha, 7, 'sha256:' + 'a' * 64, 'fixture-maintainer')
            self.assertEqual((self.root / 'releases.json').read_bytes(), before)
        self.assertEqual(json.loads(before)['releases'][0]['commit'], self.sha)

    def test_promotion_from_another_directory_gates_this_clone(self):
        source, root = Path(__file__).resolve().parents[1] / 'bin', self.root.resolve()
        (root / 'bin').mkdir()
        for name in ('marketplace-release', 'check-marketplace'):
            shutil.copy(source / name, root / 'bin' / name)
        elsewhere = tempfile.TemporaryDirectory()
        self.addCleanup(elsewhere.cleanup)
        cwd = Path(elsewhere.name).resolve()
        log, artifact = cwd / 'gate.json', 'sha256:' + 'a' * 64
        gate = root / 'bin/sdlc-release'
        gate.write_text(GATE.format(python=sys.executable, script=str(source / 'sdlc-release'), log=str(log),
                                    acceptance=self.record['provenance']['acceptance']))
        gate.chmod(0o755)
        # The relative case runs this repository's script, so only its --root names the fixture clone.
        for label, scripts, option in (('default', root / 'bin', []), ('relative', source, ['--root', os.path.relpath(root, cwd)])):
            with self.subTest(root=label):
                log.unlink(missing_ok=True)
                self.write('releases.json', {'schema': 1, 'releases': []})
                result = subprocess.run([sys.executable, str(scripts / 'marketplace-release'), *option, 'promote',
                                         '--name', 'sample', '--harness', 'claude-code', '--commit', self.sha, '--issue', '7',
                                         '--artifact', artifact, '--expected-actor', 'fixture-maintainer'],
                                        cwd=cwd, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(log.read_text()),
                                 ['acoz-labs/quickstop', 7, self.sha, artifact, 'fixture-maintainer', str(root)])
                self.assertEqual(json.loads((root / 'releases.json').read_text())['releases'], [self.record])
