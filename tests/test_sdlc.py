import importlib.machinery
import importlib.util
import json
import base64
import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

loader = importlib.machinery.SourceFileLoader('sdlc', str(Path(__file__).resolve().parents[1] / 'bin/sdlc'))
spec = importlib.util.spec_from_loader(loader.name, loader)
sdlc = importlib.util.module_from_spec(spec)
loader.exec_module(sdlc)

class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.pr = {'user': {'login': 'Builder'}, 'head': {'sha': 'a'*40}}
    def review(self, actor='Reviewer', head='a'*40, state='APPROVED', id=1):
        return {'id': id, 'user': {'login': actor}, 'commit_id': head, 'state': state, 'submitted_at': str(id)}
    def test_rejects_self_stale_and_unauthorized_approval(self):
        for review, permissions in [(self.review('Builder'), {'builder':'admin'}),
                                    (self.review(head='b'*40), {'reviewer':'write'}),
                                    (self.review(), {'reviewer':'read'})]:
            with self.subTest(review=review), self.assertRaises(sdlc.Failure):
                sdlc.approval(self.pr, [review], permissions)
    def test_change_request_requires_resolution(self):
        reviews=[self.review(),self.review(state='CHANGES_REQUESTED',id=2)]
        with self.assertRaises(sdlc.Failure):sdlc.approval(self.pr,reviews,{'reviewer':'write'})
        sdlc.approval(self.pr,reviews+[self.review(id=3)],{'reviewer':'write'})
    def test_dismissal_revokes_approval(self):
        with self.assertRaises(sdlc.Failure):
            sdlc.approval(self.pr,[self.review(),self.review(state='DISMISSED',id=2)],{'reviewer':'write'})
    def test_missing_pending_failed_and_skipped_checks_fail(self):
        for state in ['pending','failure','skipped',None]:
            with self.subTest(state=state), self.assertRaises(sdlc.Failure):
                sdlc.checks_pass(['ci'],[] if state is None else [{'id':1,'name':'ci','status':'completed','conclusion':state}],[])
    def test_latest_check_overrides_old_success(self):
        checks=[{'id':i,'name':'ci','status':'completed','conclusion':c} for i,c in [(1,'success'),(2,'failure')]]
        with self.assertRaises(sdlc.Failure):sdlc.checks_pass(['ci'],checks,[])
        checks.append({'id':3,'name':'ci','status':'completed','conclusion':'success'})
        sdlc.checks_pass(['ci'],checks,[])
    def test_status_failure_cannot_be_hidden_by_check(self):
        with self.assertRaises(sdlc.Failure):
            sdlc.checks_pass(['ci'],[{'id':1,'name':'ci','status':'completed','conclusion':'success'}],
                            [{'id':2,'context':'ci','state':'failure'}])
    def test_wrong_actor_refused_before_pr_read(self):
        with patch.object(sdlc,'gh',return_value={'login':'Unexpected'}) as api:
            with self.assertRaises(sdlc.Failure):sdlc.review('o/r',1,['ci'],'Expected')
            self.assertEqual(api.call_count,1)
    def test_classifier_keeps_executable_and_policy_changes_in_review(self):
        self.assertEqual(sdlc.classify(['README.md','docs/architecture.md']),'documentation')
        for name in ['AGENTS.md','CLAUDE.md','docs/operations/sdlc.md','docs/example.py','docs/page.mdx','.github/workflows/ci.yml','bin/run','docs/SKILL.md']:
            self.assertEqual(sdlc.classify(['README.md',name]),'code')
    def test_local_approval_helper_requires_published_independent_evidence(self):
        from unittest.mock import Mock
        config = {'verification_mode': 'local', 'validation': ['bin/ci']}
        module = Mock()
        module.Failure = RuntimeError
        module.trusted_receipt.side_effect = RuntimeError('missing evidence')
        pr = dict(self.pr, number=3)
        with patch.object(sdlc, 'gh', return_value={'content': base64.b64encode(json.dumps(config).encode()).decode()}), \
             patch.object(sdlc, 'evidence_module', return_value=module):
            with self.assertRaisesRegex(sdlc.Failure, 'missing evidence'):
                sdlc.published_local_evidence('o/r', pr, ['reviewer'])
        self.assertEqual(module.trusted_receipt.call_args.args[-1], ['Builder'])
        self.assertEqual(module.trusted_receipt.call_args.kwargs['eligible'], ['reviewer'])
    def test_documentation_author_can_validate_own_documentation_pr(self):
        from unittest.mock import Mock
        config = {'verification_mode': 'local', 'validation': ['bin/ci']}
        pr = dict(self.pr, state='open', draft=False)
        module = Mock()
        module.Failure = RuntimeError
        def api(endpoint):
            if endpoint == 'user': return {'login': 'Builder'}
            if endpoint.endswith('/permission'): return {'permission': 'maintain'}
            if '/contents/' in endpoint: return {'content': base64.b64encode(json.dumps(config).encode()).decode()}
            if endpoint == 'repos/o/r/pulls/3': return pr
            raise AssertionError(endpoint)
        with patch.object(sdlc, 'gh', side_effect=api), patch.object(sdlc, 'pages', return_value=[{'filename': 'README.md'}]), \
             patch.object(sdlc, 'evidence_module', return_value=module):
            sdlc.review('o/r', 3, [], 'Builder', config=config)
        self.assertEqual(module.trusted_receipt.call_args.args[-1], [])
    def test_local_service_requires_actual_acceptance_and_release_contract(self):
        config = {'verification_mode': 'local', 'delivery_profile': 'service', 'validation': ['bin/ci']}
        with self.assertRaises(sdlc.Failure):
            sdlc.validate_config(config)
        config.update(acceptance_criteria=['runtime'], release_criteria=['deployed-digest'], delivery_runbook='docs/delivery.md')
        sdlc.validate_config(config)

class ApplyTests(unittest.TestCase):
    def test_version_marker_is_managed(self):
        self.assertIn('SDLC_VERSION', sdlc.MANAGED)
    def test_published_version_matches_contract_docs(self):
        root = Path(__file__).resolve().parents[1]
        self.assertEqual((root / 'SDLC_VERSION').read_text().strip(), sdlc.VERSION)
        for name in ('docs/operations/sdlc.md', 'docs/operations/repo-standard.md'):
            self.assertIn('`' + sdlc.VERSION + '`', (root / name).read_text())
    def test_version_marker_propagates_and_drift_is_detected(self):
        with patch.object(sdlc,'VERSION','2026.09.18.3'):
            self.write_source('first')
        sdlc.apply(self.source,self.target,True)
        (self.target/'SDLC_VERSION').write_text('2026.09.18.3\n')
        (self.source/'SDLC_VERSION').write_text(sdlc.VERSION+'\n')
        with patch.object(sdlc,'MANAGED',['docs/managed.md','SDLC_VERSION']):
            sdlc.stamp(self.source)
        sdlc.apply(self.source,self.target)
        self.assertEqual((self.target/'SDLC_VERSION').read_text(),sdlc.VERSION+'\n')
        (self.target/'SDLC_VERSION').write_text('stale\n')
        self.assertIn('SDLC_VERSION',sdlc.differences(self.target,sdlc.load_manifest(self.target)))
        with self.assertRaises(sdlc.Failure):sdlc.apply(self.source,self.target)
    def test_new_marker_ownership_refuses_unknown_local_content_before_writes(self):
        sdlc.apply(self.source,self.target,True)
        (self.target/'SDLC_VERSION').write_text('local-customization\n')
        (self.source/'SDLC_VERSION').write_text(sdlc.VERSION+'\n')
        (self.source/'docs/managed.md').write_text('second')
        with patch.object(sdlc,'MANAGED',['docs/managed.md','SDLC_VERSION']):
            sdlc.stamp(self.source)
        with self.assertRaisesRegex(sdlc.Failure,'reconciliation'):
            sdlc.apply(self.source,self.target)
        self.assertEqual((self.target/'SDLC_VERSION').read_text(),'local-customization\n')
        self.assertEqual((self.target/'docs/managed.md').read_text(),'first')
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.source=self.root/'source';self.target=self.root/'target'
        for p in [self.source,self.target]:
            p.mkdir();subprocess.run(['git','init','-q',str(p)],check=True)
        self.write_source('first')
    def write_source(self,text):
        (self.source/'docs').mkdir(exist_ok=True);(self.source/'docs/managed.md').write_text(text)
        with patch.object(sdlc,'MANAGED',['docs/managed.md']):sdlc.stamp(self.source)
    def test_initial_adoption_explicit_and_repeat_idempotent(self):
        with self.assertRaises(sdlc.Failure):sdlc.apply(self.source,self.target)
        sdlc.apply(self.source,self.target,True);sdlc.apply(self.source,self.target)
        self.assertEqual((self.target/'docs/managed.md').read_text(),'first')
    def test_drift_refused_and_product_content_preserved(self):
        (self.target/'product.txt').write_text('application')
        sdlc.apply(self.source,self.target,True)
        (self.target/'docs/managed.md').write_text('custom')
        self.write_source('second')
        with self.assertRaises(sdlc.Failure):sdlc.apply(self.source,self.target)
        self.assertEqual((self.target/'docs/managed.md').read_text(),'custom')
        self.assertEqual((self.target/'product.txt').read_text(),'application')
    def test_invalid_source_refused_before_target_writes(self):
        (self.source/'docs/managed.md').write_text('unstamped')
        with self.assertRaises(sdlc.Failure):sdlc.apply(self.source,self.target,True)
        self.assertFalse((self.target/'docs').exists())
    def test_symlink_and_traversal_refused(self):
        outside=self.root/'outside';outside.mkdir()
        (self.target/'docs').symlink_to(outside,target_is_directory=True)
        with self.assertRaises(sdlc.Failure):sdlc.apply(self.source,self.target,True)
        self.assertFalse(list(outside.iterdir()))
        with self.assertRaises(sdlc.Failure):sdlc.path(self.target,'../outside/file')
    def test_interrupted_lock_does_not_claim_success(self):
        (self.target/'.git/sdlc-apply.lock').touch()
        with self.assertRaises(sdlc.Failure):sdlc.apply(self.source,self.target,True)
        self.assertFalse((self.target/'docs').exists())
    def test_changed_source_updates_existing_install(self):
        sdlc.apply(self.source,self.target,True);self.write_source('second')
        sdlc.apply(self.source,self.target)
        self.assertEqual((self.target/'docs/managed.md').read_text(),'second')
    def write_starters(self):
        starters=self.source/'.sdlc/starters'
        for name in sdlc.STARTERS:
            (starters/name).parent.mkdir(parents=True,exist_ok=True);(starters/name).write_text('starter '+name)
    def test_missing_starters_added_and_existing_left_alone(self):
        self.write_starters()
        (self.target/'CLAUDE.md').write_text('repo-owned')
        sdlc.apply(self.source,self.target,True)
        self.assertEqual((self.target/'CLAUDE.md').read_text(),'repo-owned')
        for name in sdlc.STARTERS[1:]:
            self.assertEqual((self.target/name).read_text(),'starter '+name)
        self.assertFalse(set(sdlc.STARTERS)&set(sdlc.load_manifest(self.target)['files']))
        (self.target/'REVIEW.md').write_text('edited')
        self.assertEqual(sdlc.differences(self.target,sdlc.load_manifest(self.target)),[])
        output=io.StringIO()
        with contextlib.redirect_stdout(output):sdlc.apply(self.source,self.target)
        self.assertEqual(json.loads(output.getvalue())['starters'],[])
        self.assertEqual((self.target/'REVIEW.md').read_text(),'edited')
    def test_source_without_starters_adds_none(self):
        sdlc.apply(self.source,self.target,True)
        self.assertFalse(any((self.target/name).exists() for name in sdlc.STARTERS))
    def test_symlinked_starter_directory_refused_before_writes(self):
        self.write_starters()
        outside=self.root/'outside';outside.mkdir()
        (self.target/'.claude').symlink_to(outside,target_is_directory=True)
        with self.assertRaises(sdlc.Failure):sdlc.apply(self.source,self.target,True)
        self.assertFalse(list(outside.iterdir()))
        self.assertFalse((self.target/'docs').exists())
    def snapshot(self):
        return {str(p.relative_to(self.target)):p.read_bytes() if p.is_file() else None
                for p in self.target.rglob('*') if '.git' not in p.relative_to(self.target).parts}
    def test_file_where_a_starter_directory_goes_refused_before_writes(self):
        sdlc.apply(self.source,self.target,True)
        self.write_starters();self.write_source('second')
        (self.target/'.claude').write_text('a file, not a directory')
        before=self.snapshot()
        with self.assertRaisesRegex(sdlc.Failure,'not a directory'):sdlc.apply(self.source,self.target)
        self.assertEqual(self.snapshot(),before)
        self.assertFalse((self.target/'.git/sdlc-apply.lock').exists())
    def test_rollback_finishes_every_entry_and_keeps_lock_when_a_restore_fails(self):
        sdlc.apply(self.source,self.target,True)
        self.write_starters();self.write_source('second')
        write,unlink=Path.write_bytes,Path.unlink
        def fail_on_manifest(p,data):
            if p==self.target.resolve()/sdlc.MANIFEST:raise OSError('disk full')
            return write(p,data)
        def fail_on_claude(p,*args,**kwargs):
            if p.name=='CLAUDE.md':raise OSError('busy')
            return unlink(p,*args,**kwargs)
        with patch.object(Path,'write_bytes',fail_on_manifest),patch.object(Path,'unlink',fail_on_claude):
            with self.assertRaisesRegex(sdlc.Failure,'Rollback incomplete.*CLAUDE.md'):
                sdlc.apply(self.source,self.target)
        self.assertEqual((self.target/'docs/managed.md').read_text(),'first')
        self.assertFalse((self.target/'docs/repository.md').exists())
        self.assertTrue((self.target/'.git/sdlc-apply.lock').exists())
    def test_failure_after_starter_write_rolls_back_files_and_directories(self):
        self.write_starters()
        original=Path.write_bytes
        def fail_on_manifest(p,data):
            if p==self.target.resolve()/sdlc.MANIFEST:raise OSError('disk full')
            return original(p,data)
        with patch.object(Path,'write_bytes',fail_on_manifest):
            with self.assertRaises(OSError):sdlc.apply(self.source,self.target,True)
        self.assertEqual(sorted(p.name for p in self.target.iterdir()),['.git'])

class AuditTests(unittest.TestCase):
    def test_code_hidden_before_documentation_tip_is_rejected(self):
        def api(endpoint):
            if endpoint.endswith('/permission'):return {'permission':'write'}
            raise AssertionError(endpoint)
        with patch.dict(os.environ,{'GITHUB_ACTOR':'Maintainer'}), patch.object(sdlc,'gh',side_effect=api), \
             patch.object(sdlc,'pushed_commits',return_value=['code','docs']), \
             patch.object(sdlc,'changed_files',side_effect=lambda repo,sha:['app.py'] if sha=='code' else ['README.md']), \
             patch.object(sdlc,'pages',return_value=[]):
            with self.assertRaises(sdlc.Failure):sdlc.audit('o/r','before','after')
    def test_documentation_push_requires_maintainer(self):
        with patch.dict(os.environ,{'GITHUB_ACTOR':'Reader'}),patch.object(sdlc,'gh',return_value={'permission':'read'}):
            with self.assertRaises(sdlc.Failure):sdlc.audit('o/r','before','after')
    def test_renames_include_old_path(self):
        with patch.object(sdlc,'gh',return_value={'files':[{'filename':'docs/old.md','previous_filename':'bin/run'}]}):
            self.assertEqual(sdlc.classify(sdlc.changed_files('o/r','sha')),'code')
    def test_non_fast_forward_push_rejected(self):
        with patch.object(sdlc,'gh',return_value={'status':'diverged','commits':[],'total_commits':0}):
            with self.assertRaises(sdlc.Failure):sdlc.pushed_commits('o/r','before','after')

class CascadeTests(unittest.TestCase):
    def test_all_active_targets_attempted_and_failure_persisted(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=root/'source';source.mkdir();workspace=root/'work'
            def command(*args,cwd=None):
                if args[:3]==('git','rev-parse','HEAD'):return 'a'*40
                if args[:3]==('git','status','--porcelain'):return ''
                if args[:2]==('git','clone'):raise sdlc.Failure('offline')
                raise AssertionError(args)
            with patch.object(sdlc,'load_manifest',return_value={'schema':1,'version':'v','files':{}}), \
                 patch.object(sdlc,'differences',return_value=[]),patch.object(sdlc,'run',side_effect=command), \
                 patch.object(sdlc,'inventory',return_value=['o/first','o/second']), \
                 patch.object(sdlc,'gh',return_value={'default_branch':'main'}):
                with self.assertRaises(sdlc.Failure):sdlc.cascade(source,workspace,'o',True)
            receipt=json.loads((workspace/'cascade-receipt.json').read_text())
            self.assertFalse(receipt['complete'])
            self.assertEqual(set(receipt['repositories']),{'o/first','o/second'})
            self.assertTrue(all(r['state']=='unresolved' for r in receipt['repositories'].values()))
    def test_inventory_growth_prevents_completion(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=root/'source';source.mkdir();workspace=root/'work'
            with patch.object(sdlc,'load_manifest',return_value={'schema':1,'version':'2026.11.05.12','files':{}}), \
                 patch.object(sdlc,'differences',return_value=[]), \
                 patch.object(sdlc,'run',side_effect=['a'*40,'']), \
                 patch.object(sdlc,'check_source'), \
                 patch.object(sdlc,'published_version',return_value='2026.11.05.12'), \
                 patch.object(sdlc,'inventory',side_effect=[[],['o/new']]):
                with self.assertRaises(sdlc.Failure):sdlc.cascade(source,workspace,'o',verify=True)
            receipt=json.loads((workspace/'cascade-receipt.json').read_text())
            self.assertFalse(receipt['complete']);self.assertFalse(receipt['inventory_stable'])

class FakeTemplateSource:
    """Answers the gh and git calls the lag check makes, from made-up data only."""
    def __init__(self, manifests, origin='https://github.com/o/template.git'):
        self.manifests, self.origin, self.calls = manifests, origin, []
    def __call__(self, *args, cwd=None):
        self.calls.append(args)
        if args[:4] == ('git', 'remote', 'get-url', 'origin'):
            if self.origin is None: raise sdlc.Failure('git operation failed (exit 2)')
            return self.origin + '\n'
        if args[:2] == ('gh', 'api') and args[2:4] == ('-H', 'Accept: application/vnd.github.raw'):
            repo = args[4].removeprefix('repos/').removesuffix('/contents/.sdlc/managed.json')
            body = self.manifests.get(repo)
            if body is None: raise sdlc.Failure('gh operation failed (exit 1)')
            return body if isinstance(body, str) else json.dumps(body)
        if args[:2] == ('git', 'rev-parse'): return 'a'*40
        if args[:2] == ('git', 'status'): return ''
        raise AssertionError(args)

def manifest(version):
    return {'schema': 1, 'version': version, 'files': {}}

class LagTests(unittest.TestCase):
    def behind(self, manifests, repos, *args):
        fake = FakeTemplateSource(manifests)
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sdlc, 'run', side_effect=fake), patch.object(sdlc, 'inventory', return_value=repos) as inventory, \
             patch('sys.argv', ['sdlc', 'behind', '--org', 'o', *args]), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = sdlc.main()
        return code, out.getvalue(), err.getvalue(), fake, inventory
    def test_repository_one_version_behind_is_reported(self):
        code, out, err, _, _ = self.behind({'o/template': manifest('2026.11.05.11'), 'o/a': manifest('2026.11.05.11'),
                                            'o/b': manifest('2026.11.05.10')}, ['o/a', 'o/b'], '--template', 'o/template')
        self.assertEqual(code, 3)
        report = json.loads(out)
        self.assertEqual(report['behind'], ['o/b'])
        self.assertEqual(report['repositories']['o/a'], {'version': '2026.11.05.11', 'state': 'current'})
        self.assertIn('behind: o/b', err)
    def test_current_repositories_pass(self):
        code, out, err, _, _ = self.behind({'o/template': manifest('2026.11.05.11'), 'o/a': manifest('2026.11.05.11')},
                                           ['o/a'], '--template', 'o/template')
        self.assertEqual((code, err), (0, ''))
        report = json.loads(out)
        self.assertEqual((report['behind'], report['ahead'], report['unreadable']), ([], [], []))
    def test_repository_ahead_of_template_is_not_current(self):
        code, out, _, _, _ = self.behind({'o/a': manifest('2026.11.05.12')}, ['o/a'], '--latest', '2026.11.05.11')
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out)['ahead'], ['o/a'])
    def test_versions_compare_numerically(self):
        code, out, _, _, _ = self.behind({'o/a': manifest('2026.11.05.9')}, ['o/a'], '--latest', '2026.11.05.11')
        self.assertEqual((code, json.loads(out)['behind']), (3, ['o/a']))
    def test_unreachable_template_fails_closed(self):
        code, out, err, fake, inventory = self.behind({'o/a': manifest('2026.11.05.11')}, ['o/a'], '--template', 'o/gone')
        self.assertEqual((code, out), (1, ''))
        self.assertIn('Cannot read the latest template version from o/gone', err)
        self.assertIn('lag is unknown, not current', err)
        self.assertEqual(len(fake.calls), 1)
        inventory.assert_not_called()
    def test_malformed_template_manifest_fails_closed(self):
        for body in ['not json', [manifest('2026.11.05.11')], {'schema': 1}, manifest(20261105), manifest(None),
                     manifest('2026.11.x'), manifest('')]:
            with self.subTest(body=body):
                code, out, err, _, inventory = self.behind({'o/template': body}, ['o/a'], '--template', 'o/template')
                self.assertEqual((code, out), (1, ''))
                self.assertIn('lag is unknown, not current', err)
                inventory.assert_not_called()
    def test_unreadable_repository_fails_the_check_over_a_behind_one(self):
        code, out, err, _, _ = self.behind({'o/b': manifest('2026.11.05.10')}, ['o/a', 'o/b'], '--latest', '2026.11.05.11')
        self.assertEqual(code, 1)
        report = json.loads(out)
        self.assertEqual((report['unreadable'], report['behind']), (['o/a'], ['o/b']))
        self.assertIn('Lag check incomplete, not current: unreadable: o/a; behind: o/b', err)
    def test_malformed_repository_manifests_are_unreadable(self):
        for body in ['not json', [manifest('2026.11.05.11')], 'null', {'schema': 1}, manifest(20261105), manifest(None),
                     manifest('2026.11.x'), manifest('2026.11.05'), manifest('2026.11.05.11.0'), manifest('١.٢')]:
            with self.subTest(body=body):
                code, out, _, _, _ = self.behind({'o/a': body}, ['o/a'], '--latest', '2026.11.05.11')
                self.assertEqual(code, 1)
                self.assertEqual(json.loads(out)['repositories']['o/a']['state'], 'unreadable')
    def test_part_count_mismatch_is_unreadable_not_behind(self):
        code, out, _, _, _ = self.behind({'o/a': manifest('2026.11.05')}, ['o/a'], '--latest', '2026.11.05.0')
        report = json.loads(out)
        self.assertEqual((code, report['unreadable'], report['behind']), (1, ['o/a'], []))
    def test_malformed_latest_fails_before_any_read(self):
        for value in ['1..2', '', 'v1', '2026.11.05.11 ']:
            with self.subTest(value=value):
                code, out, _, fake, inventory = self.behind({}, ['o/a'], '--latest', value)
                self.assertEqual((code, out, fake.calls), (1, '', []))
                inventory.assert_not_called()
    def test_latest_reads_no_template(self):
        code, _, _, fake, _ = self.behind({'o/a': manifest('2026.11.05.11')}, ['o/a'], '--latest', '2026.11.05.11')
        self.assertEqual(code, 0)
        self.assertEqual([c[4] for c in fake.calls], ['repos/o/a/contents/.sdlc/managed.json'])
    def test_invalid_template_name_refused_before_any_request(self):
        for value in ['a', 'a/b/c', '../x', 'a/..', './b', 'a b/c', 'a/b?ref=x', '', '/b']:
            with self.subTest(value=value):
                code, out, err, fake, inventory = self.behind({}, ['o/a'], '--template', value)
                self.assertEqual((code, out, fake.calls), (1, '', []))
                self.assertIn('Invalid repository name', err)
                inventory.assert_not_called()
    def test_inventory_failure_fails_closed(self):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sdlc, 'pages', side_effect=sdlc.Failure('gh operation failed (exit 1)')), \
             patch('sys.argv', ['sdlc', 'behind', '--org', 'o', '--latest', '2026.11.05.11']), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(sdlc.main(), 1)
        self.assertEqual(out.getvalue(), '')
    def test_template_and_latest_are_exclusive_and_one_is_required(self):
        for args in [[], ['--template', 'o/t', '--latest', '1']]:
            with self.subTest(args=args), patch('sys.argv', ['sdlc', 'behind', '--org', 'o', *args]), \
                 contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exit:
                sdlc.main()
            self.assertEqual(exit.exception.code, 2)

class CascadeLagTests(unittest.TestCase):
    def cascade(self, manifests, verify=True, version='2026.11.05.12', origin='https://github.com/o/template.git'):
        fake = FakeTemplateSource(manifests, origin)
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        root = Path(folder.name); source = root/'source'; source.mkdir(); workspace = root/'work'
        with patch.object(sdlc, 'load_manifest', return_value=manifest(version)), \
             patch.object(sdlc, 'differences', return_value=[]), patch.object(sdlc, 'run', side_effect=fake), \
             patch.object(sdlc, 'inventory', return_value=[]), contextlib.redirect_stdout(io.StringIO()):
            try:
                sdlc.cascade(source, workspace, 'o', verify=verify)
                error = None
            except sdlc.Failure as e:
                error = str(e)
        path = workspace/'cascade-receipt.json'
        return error, json.loads(path.read_text()) if path.exists() else None, fake
    def test_source_matching_template_completes(self):
        error, receipt, _ = self.cascade({'o/template': manifest('2026.11.05.12')})
        self.assertIsNone(error)
        self.assertTrue(receipt['complete'])
        self.assertEqual(receipt['lag'], {'behind': [], 'ahead': [], 'unreadable': []})
    def test_source_older_than_template_fails_first(self):
        error, receipt, fake = self.cascade({'o/template': manifest('2026.11.05.13')})
        self.assertIn('Cascade source is 2026.11.05.12, but the template\'s default branch is 2026.11.05.13', error)
        self.assertIn('cascade 2026.11.05.13 from a fresh clone of the merged template', error)
        self.assertIsNone(receipt)
    def test_source_newer_than_template_fails(self):
        error, receipt, _ = self.cascade({'o/template': manifest('2026.11.05.11')})
        self.assertIn('has not merged', error)
        self.assertIsNone(receipt)
    def test_source_check_fails_closed(self):
        for manifests, origin, message in [
                ({}, 'https://github.com/o/template.git', 'lag is unknown, not current'),
                ({'o/template': manifest('2026.11.05.12')}, 'https://gitlab.com/o/template.git', 'not a GitHub repository'),
                ({'o/template': manifest('2026.11.05.12')}, None, 'git operation failed'),
                ({}, 'git@github.com:o/a/../b.git', 'Invalid repository name')]:
            with self.subTest(origin=origin):
                error, receipt, _ = self.cascade(manifests, origin=origin)
                self.assertIn(message, error)
                self.assertIsNone(receipt)
    def test_ssh_origin_accepted(self):
        error, _, _ = self.cascade({'o/template': manifest('2026.11.05.12')}, origin='git@github.com:o/template.git')
        self.assertIsNone(error)
    def verify_with(self, published, completes=False):
        fake = FakeTemplateSource(dict(published, **{'o/template': manifest('2026.11.05.12')}))
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        root = Path(folder.name); source = root/'source'; source.mkdir(); workspace = root/'work'
        repos = sorted(r for r in published)
        self.source, self.workspace = source, workspace
        def command(*args, cwd=None):
            # The workspace clones agree with the template; only the API read differs.
            if args[:2] == ('git', 'show'): return json.dumps(manifest('2026.11.05.12')) if args[2].endswith(sdlc.MANIFEST) else json.dumps({})
            if args[:2] == ('git', 'clone') or args[:2] == ('git', 'fetch'): return ''
            if args[:3] == ('git', 'remote', 'get-url') and Path(cwd) != source.resolve(): return 'https://github.com/' + repos[0] + '.git'
            return fake(*args, cwd=cwd)
        with patch.object(sdlc, 'load_manifest', return_value=manifest('2026.11.05.12')), \
             patch.object(sdlc, 'differences', return_value=[]), patch.object(sdlc, 'run', side_effect=command), \
             patch.object(sdlc, 'gh', return_value={'default_branch': 'main'}), patch.object(sdlc, 'validate_config'), \
             patch.object(sdlc, 'inventory', return_value=repos), contextlib.redirect_stdout(io.StringIO()):
            try:
                sdlc.cascade(source, workspace, 'o', verify=True)
                error = None
            except sdlc.Failure as e:
                error = str(e)
        self.assertEqual(error is None, completes)
        return error, json.loads((workspace/'cascade-receipt.json').read_text())
    def test_current_repository_completes_verify(self):
        error, receipt = self.verify_with({'o/a': manifest('2026.11.05.12')}, completes=True)
        self.assertEqual(receipt['repositories']['o/a']['state'], 'verified')
        self.assertTrue(receipt['complete'])
        self.assertEqual(receipt['lag'], {'behind': [], 'ahead': [], 'unreadable': []})
    def test_preparation_drops_stale_lag(self):
        error, receipt = self.verify_with({'o/a': manifest('2026.11.05.11')})
        self.assertEqual(receipt['lag']['behind'], ['o/a'])
        workspace = self.workspace
        with patch.object(sdlc, 'load_manifest', return_value=manifest('2026.11.05.12')), \
             patch.object(sdlc, 'differences', return_value=[]), \
             patch.object(sdlc, 'run', side_effect=FakeTemplateSource({})), \
             patch.object(sdlc, 'inventory', return_value=[]), contextlib.redirect_stdout(io.StringIO()):
            sdlc.cascade(self.source, workspace, 'o')
        self.assertNotIn('lag', json.loads((workspace/'cascade-receipt.json').read_text()))
    def test_repository_behind_on_default_branch_fails_verify(self):
        error, receipt = self.verify_with({'o/a': manifest('2026.11.05.11')})
        self.assertEqual(receipt['repositories']['o/a']['state'], 'verified')
        self.assertEqual(receipt['lag']['behind'], ['o/a'])
        self.assertFalse(receipt['complete'])
        self.assertIn('not at target version 2026.11.05.12: behind: o/a', error)
    def test_unreadable_repository_fails_verify(self):
        error, receipt = self.verify_with({'o/a': 'not json'})
        self.assertEqual(receipt['lag']['unreadable'], ['o/a'])
        self.assertFalse(receipt['complete'])
        self.assertIn('unreadable: o/a', error)
    def test_preparation_makes_no_lag_call(self):
        error, receipt, fake = self.cascade({}, verify=False)
        self.assertIsNone(error)
        self.assertNotIn('lag', receipt)
        self.assertFalse(receipt['complete'])
        self.assertFalse(any(c[:2] == ('gh', 'api') or c[:3] == ('git', 'remote', 'get-url') for c in fake.calls))

if __name__=='__main__':unittest.main()
