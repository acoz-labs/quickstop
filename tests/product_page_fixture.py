"""A synthetic marketplace, and fake Cloudflare, GitHub and page addresses, for the product-page tests."""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'site'))

from product_page import DOMAIN, build, live, program  # noqa: E402
from product_page.cloudflare import PREVIEW, PRODUCTION, ZONE  # noqa: E402

ACCOUNT, TOKEN, ZONE_ID = '0123456789abcdef0123456789abcdef', 'test-cloudflare-token', 'fedcba9876543210fedcba9876543210'
SECRETS = (TOKEN, ACCOUNT, 'upload-token', 'finished-token')
# As mandalore.acoz.dev, in the same zone, served it on 2026-12-31, with its token replaced.
ANALYTICS = (REPO / 'tests/fixtures/product-page/analytics.html').read_bytes()
SKILL = '---\nname: {name}\ndescription: {description}\n---\nBody\n'


class Marketplace:
    """A repository with plugins alpha and beta, both released as 1.0.0. Alpha is newer on the shelf."""

    def __init__(self, root):
        self.root = Path(root)
        shutil.copytree(REPO / 'site/page', self.root / 'site/page')
        shutil.rmtree(self.root / 'site/page/art')
        self.catalog = {'schema': 1, 'name': 'quickstop', 'display_name': 'Quickstop', 'description': 'Synthetic marketplace', 'plugins': []}
        self.copy = {'schema': 1, 'plugins': {}}
        self.records, self.plugins = {}, {}
        self.git('init', '-q', '-b', 'main')
        self.add('beta', 1)
        self.add('alpha', 2)
        self.release('beta', '1.0.0')
        self.release('alpha', '1.0.0')

    def git(self, *args):
        settings = ('user.name=Fixture', 'user.email=fixture@example.invalid', 'commit.gpgsign=false', 'maintenance.auto=false', 'gc.auto=0')
        return subprocess.run(['git', '-C', str(self.root), *(part for one in settings for part in ('-c', one)), *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def write(self, path, data):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data) if isinstance(data, dict) else data, encoding='utf-8')

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-q', '--allow-empty', '-m', 'Synthetic change')
        return self.head()

    def head(self):
        return self.git('rev-parse', 'HEAD')

    def add(self, name, stock, art=True):
        """A candidate plugin with its copy and art. It isn't released yet."""
        self.catalog['plugins'].append({'name': name, 'description': f'Synthetic {name}', 'category': 'Productivity', 'targets': {
            'claude-code': {'format': 'claude-plugin', 'path': f'plugins/{name}', 'acceptance': 'docs/acceptance/sample.md'}}})
        self.copy['plugins'][name] = {'title': name.title(), 'stock': stock, 'description': [f'About {name}.'], 'note': f'Note on {name}.'}
        self.write('docs/acceptance/sample.md', 'Synthetic acceptance procedure')
        self.write(f'plugins/{name}/README.md', 'Synthetic package')
        self.write(f'plugins/{name}/skills/{name}/SKILL.md', SKILL.format(name=name, description=f'Does {name}. Use it often.'))
        self.manifest(name, '1.0.0')
        if art:
            self.write(f'site/page/art/{name}.svg', f'<svg xmlns="http://www.w3.org/2000/svg" id="{name}-art"></svg>\n')

    def manifest(self, name, version, **more):
        self.plugins[name] = {'name': name, 'description': f'Synthetic {name}', 'version': version, **more}
        self.write(f'plugins/{name}/.claude-plugin/plugin.json', self.plugins[name])

    def save(self):
        """Write the lists from what is held here, and commit."""
        self.write('catalog.json', self.catalog)
        self.write('site/storefront.json', self.copy)
        self.write('releases.json', {'schema': 1, 'releases': list(self.records.values())})
        build.marketplace.validate(self.root, write=True)
        return self.commit()

    def release(self, name, version, **more):
        """The two steps of a release: its commit, then its pointer. Returns the pointer's commit."""
        self.manifest(name, version, **more)
        self.write('catalog.json', self.catalog)
        commit = self.commit()
        target = next(plugin for plugin in self.catalog['plugins'] if plugin['name'] == name)['targets']['claude-code']
        self.records[name] = {
            'name': name, 'harness': 'claude-code', 'commit': commit, 'sha256': build.marketplace.package_digest(self.root, target['path'], commit),
            'target': target, 'manifest': self.plugins[name], 'provenance': {
                'kind': 'sdlc-accepted', 'issue': 7, 'artifact': 'sha256:' + commit.ljust(64, '0'),
                'acceptance': f'https://github.com/acoz-labs/quickstop/issues/7#issuecomment-{int(commit[:8], 16)}'}}
        return self.save()


def tagged_as_live(headers):
    """What the zone did on 2026-12-31: every HTML answer has the script unless the request says Accept: */*."""
    return headers.get('Accept') != '*/*'


class Cut(Exception):
    """Drop the connection without an answer."""


def server(test, answer):
    """Serve answer(method, path, headers, body) -> (status, headers, body) on this computer."""
    class Handler(BaseHTTPRequestHandler):
        def handle_any(self):
            body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            try:
                status, headers, data = answer(self.command, self.path, self.headers, body)
            except Cut:
                self.close_connection = True
                return
            self.send_response(status)
            for key, value in {**headers, 'Content-Length': str(len(data))}.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PUT = do_DELETE = handle_any

        def log_message(self, *args):
            pass

    started = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    started.daemon_threads = True
    threading.Thread(target=started.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
    test.addCleanup(started.server_close)
    test.addCleanup(started.shutdown)
    return f'http://127.0.0.1:{started.server_port}'


class FakeCloudflare:
    """Keeps Workers, versions, deployments and domains as the real API answers them, and serves a Worker's active version."""

    def __init__(self, test):
        self.test, self.lock = test, threading.RLock()
        self.workers, self.actives, self.versions, self.store, self.pending = {}, {}, {}, {}, {}
        self.domains = [{'id': 'aa11', 'hostname': 'acoz.dev', 'service': 'acoz-dev', 'zone_id': ZONE_ID, 'zone_name': ZONE}]
        self.changes = []       # Every request that isn't a GET.
        self.refuse = ''        # 'METHOD call' answered with 403.
        self.on_serve = None    # (worker, path, headers) -> an answer instead of the page, or None.
        self.tagged = tagged_as_live
        self.gone = False
        self.on_done = None     # After a deployment, before its answer.
        self.robots = b"# Cloudflare's own rules\n\n"
        self.api = server(test, self.answer) + '/v4'

    def answer(self, method, path, headers, raw):
        with self.lock:
            if self.gone:
                raise Cut
            return self.api_call(method, path.removeprefix(f'/v4/accounts/{ACCOUNT}/workers/').split('?')[0], headers, raw)

    def api_call(self, method, call, headers, raw):
        def reply(status, result=None, *codes):
            # Repeats what it was sent, as an API's message may.
            said = f"refused for account {ACCOUNT}, {headers.get('Authorization')}: {raw[:300]}"
            errors = [{'code': code, 'message': said} for code in codes]
            return status, {'Content-Type': 'application/json'}, json.dumps({'success': not codes, 'errors': errors, 'result': result}).encode()

        if method != 'GET':
            self.changes.append(f'{method} {call}')
        if self.refuse == f'{method} {call}':
            return reply(403, None, 10000)
        if headers.get('Authorization') != 'Bearer ' + ('upload-token' if call == 'assets/upload' else TOKEN):
            return reply(401, None, 10001)
        part = call.split('/')
        body = json.loads(raw) if raw and call != 'assets/upload' else {}
        if part[0] == 'domains':
            if method == 'GET' and len(part) == 1:
                return reply(200, self.domains)
            if method == 'GET':
                held = next((one for one in self.domains if one['id'] == part[1]), None)
                return reply(200, held) if held else reply(404, None, 100114)
            if method == 'PUT':
                self.domains.append({**body, 'id': 'bb22'})
                return reply(200, body)
            self.domains = [one for one in self.domains if one['id'] != part[1]]
            return reply(200)
        if call == 'subdomain':
            return reply(200, {'subdomain': 'example'})
        if (method, call) == ('POST', 'workers'):
            self.workers[body['name']] = body
            return reply(200, body)
        if call == 'assets/upload':
            boundary = headers['Content-Type'].split('boundary=')[1].encode()
            for piece in raw.split(b'--' + boundary)[1:-1]:
                head, data = piece.strip(b'\r\n').split(b'\r\n\r\n', 1)
                key, kind = re.search(rb'name="(\w+)".*Content-Type: ([^\r]+)', head, re.DOTALL).groups()
                self.store[key.decode()] = base64.b64decode(data), kind.decode()
            return reply(201, {'jwt': 'finished-token'}) if set(self.pending.values()) <= set(self.store) else reply(202, {})
        if part[1] not in self.workers:
            return reply(404, None, 10007)
        if call.endswith('/assets-upload-session'):
            self.pending = {path: entry['hash'] for path, entry in body['manifest'].items()}
            wanted = sorted(set(self.pending.values()) - set(self.store))
            return reply(201, {'jwt': 'upload-token', 'buckets': [wanted[at:at + 4] for at in range(0, len(wanted), 4)]})
        if method == 'POST' and call.endswith('/versions'):
            name = f'{len(self.versions) + 1:08x}-0000-4000-8000-000000000000'
            self.versions[name] = {'files': {path: self.store[key] for path, key in self.pending.items()}, 'body': body}
            return reply(200, {'id': name})
        if part[0] == 'workers' and len(part) == 2:
            return reply(200, self.workers[part[1]])
        if part[0] == 'workers' and part[2] == 'versions':
            held = self.versions.get(part[3])
            return reply(200, {'id': part[3], 'annotations': held['body']['annotations']}) if held else reply(404, None, 10007)
        if call.endswith('/deployments') and method == 'GET':
            now = self.actives.get(part[1])
            return reply(200, {'deployments': [{'versions': [{'version_id': now, 'percentage': 100}]}] if now else []})
        if call.endswith('/deployments'):
            self.actives[part[1]] = body['versions'][0]['version_id']
            if self.on_done:
                self.on_done()
            return reply(200)
        raise AssertionError(f'unexpected call {method} {call}')

    def file(self, worker, path):
        files = self.versions[self.actives[worker]]['files']
        return files.get({'/': '/index.html'}.get(path, path)) or files.get('/404.html') or (b'', 'text/plain')

    def site(self, worker):
        """The Worker's address. The production one stands behind the domain, with the zone's additions."""
        def answer(method, path, headers, raw):
            with self.lock:
                attached = worker == PREVIEW or any(one['hostname'] == DOMAIN and one['service'] == worker for one in self.domains)
                if not attached or worker not in self.actives:
                    return 530, {}, b''
                instead = self.on_serve(worker, path, headers) if self.on_serve else None
                if instead:
                    return instead
                files = self.versions[self.actives[worker]]['files']
                data, kind = self.file(worker, path)
                if worker == PRODUCTION and path == '/robots.txt':
                    data = self.robots + data
                if worker == PRODUCTION and kind == 'text/html' and self.tagged(headers):
                    data = data.replace(b'</body>', ANALYTICS + b'</body>')
                found = path == '/' or path in files
                return 200 if found else 404, {'Content-Type': kind, **({'X-Robots-Tag': 'noindex'} if worker == PREVIEW else {})}, data
        return server(self.test, answer)


class Case(unittest.TestCase):
    """Runs commands in a synthetic marketplace, against the fakes. Fewer rounds than for real, unless a test asks."""

    rounds, samples = 2, 2

    @classmethod
    def setUpClass(cls):
        cls.template = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.template.cleanup)
        cls.made = Marketplace(Path(cls.template.name) / 'repo')

    def setUp(self):
        for module, name, value in ((program, 'GOOD_ROUNDS', self.rounds), (live, 'SAMPLES', self.samples)):
            changed = patch.object(module, name, value)
            changed.start()
            self.addCleanup(changed.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve()
        shutil.copytree(self.made.root, self.folder / 'repo')
        self.repo = Marketplace.__new__(Marketplace)
        self.repo.__dict__ = json.loads(json.dumps({key: value for key, value in self.made.__dict__.items() if key != 'root'}))
        self.repo.root = self.folder / 'repo'
        self.runs = 0

    def world(self):
        """Fake Cloudflare and GitHub, with both plugins published, and a program that uses them."""
        self.cloud, self.said, self.waits, self.clock, self.slow = FakeCloudflare(self), [], 0, 0.0, 0.0
        self.github, self.github_status, self.github_reads, self.on_wait, self.on_http = [], 200, 0, None, None
        self.dns, self.asked = ['127.0.0.1'], []
        self.publish_on_github('beta-v1.0.0', 'alpha-v1.0.0')

        def github(method, path, headers, raw):
            self.github_reads += 1
            self.assertIsNone(headers.get('Authorization'), 'GitHub got a credential')
            limit = {} if self.github_status == 200 else {'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': '1767225600'}
            return self.github_status, limit, json.dumps(self.github).encode()

        def plain(method, path, headers, raw):
            return self.on_http or (301, {'Location': self.program.production.https + path}, b'')

        def now():
            self.clock += self.slow
            return self.clock

        def sleep(seconds):
            self.clock += seconds
            self.waits += 1
            if self.on_wait:
                self.on_wait()

        def lookup(name):
            self.asked.append(name)
            return self.dns

        self.program = program.Program(self.repo.root, {'CLOUDFLARE_API_TOKEN': TOKEN, 'CLOUDFLARE_ACCOUNT_ID': ACCOUNT}, self.said.append)
        self.program.cloudflare_api, self.program.github_api = self.cloud.api, server(self, github)
        self.program.production = live.Target(self.cloud.site(PRODUCTION), server(self, plain))
        self.preview_url = self.cloud.site(PREVIEW)
        self.program.preview_address = lambda client: self.preview_url
        self.program.lookup, self.program.now, self.program.sleep = lookup, now, sleep
        self.program.main_tip = self.repo.head
        self.program.wait_live, self.program.wait_first = 100, 400

    def publish_on_github(self, *tags, draft=False, prerelease=False):
        self.github += [{'tag_name': tag, 'draft': draft, 'prerelease': prerelease} for tag in tags]

    def do(self, *args):
        """Run a command. Returns its receipt, if it writes one, and what it raised."""
        self.runs += 1
        path = self.folder / f'receipt-{self.runs}.json'
        raised = None
        try:
            self.program.run([*args, *([] if args[0] in ('build', 'verify') else ['--receipt', str(path)])])
        except (program.Problem, program.Stopped) as exc:
            raised = exc
        raw = path.read_text() if path.exists() else ''
        for secret in SECRETS:
            self.assertNotIn(secret, raw + '\n'.join(self.said) + str(raised), f'{args} shows a secret')
        return json.loads(raw) if raw else {}, raised

    def ok(self, *args):
        receipt, raised = self.do(*args)
        if raised:
            raise raised
        return receipt

    def fails(self, *args, words=()):
        receipt, raised = self.do(*args)
        self.assertIsNotNone(raised, f'{args} passed')
        for word in [words] if isinstance(words, str) else words:
            self.assertIn(word, str(raised))
        return receipt, raised

    def publishing(self, *more):
        return ('publish', '--worker', PRODUCTION, '--commit', self.repo.head(), *more)

    def first_publish(self):
        return self.ok(*self.publishing('--attach-domain', DOMAIN))

    def instead(self, path, change, status=200, worker=PRODUCTION, times=None):
        """Serve one path changed. times picks which of its requests, counted from 1."""
        count = [0]

        def serve(where, asked, headers):
            if where != worker or asked != path:
                return None
            count[0] += 1
            if times and count[0] not in times:
                return None
            data, kind = self.cloud.file(worker, path)
            return status, {'Content-Type': kind, **({'X-Robots-Tag': 'noindex'} if worker == PREVIEW else {})}, change(data)
        self.cloud.on_serve = serve
