import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

from product_page_fixture import (ACCOUNT, ANALYTICS, DOMAIN, PREVIEW, PRODUCTION, REPO, SECRETS, TOKEN, ZONE, ZONE_ID, Case, Cut, FakeCloudflare,
                                  build, live, program, server, tagged_as_live)
from product_page import Problem, Stopped, releases, web
from product_page.cloudflare import Cloudflare, Refused

DEPLOY = f'POST scripts/{PRODUCTION}/deployments'


def added(text):
    return lambda page: page.replace(b'</body>', text + b'</body>')


def one_byte(data):
    return data[:len(data) // 2] + bytes([data[len(data) // 2] ^ 1]) + data[len(data) // 2 + 1:]


class World(Case):
    def setUp(self):
        super().setUp()
        self.world()

    def next_release(self, name='alpha', version='1.1.0'):
        self.repo.release(name, version)
        self.publish_on_github(f'{name}-v{version}')
        return f'{name}-v{version}'

    def reword(self):
        self.repo.copy['plugins']['alpha']['note'] = 'Reworded.'
        return self.repo.save()


class PublishTests(World):
    def test_from_nothing_then_again_then_a_release(self):
        self.fails(*self.publishing(), words='--attach-domain')
        self.assertEqual(self.cloud.changes, [])
        first = self.first_publish()
        self.assertEqual((first['state'], first['deployed'], first['shows'], first['commit']), ('done', 'yes', {'alpha': '1.0.0', 'beta': '1.0.0'}, self.repo.head()))
        self.assertTrue(first['version'] and first['analytics_script'] and first['files_sha256'])
        self.assertNotIn('previous_version', first)
        self.ok('verify')
        before = len(self.cloud.changes)
        again = self.ok(*self.publishing())
        self.assertEqual((again['deployed'], again['shows'], len(self.cloud.changes)), ('no', first['shows'], before))
        tag = self.next_release()
        second = self.ok(*self.publishing('--release', tag))
        self.assertEqual((second['previous_version'], second['shows']['alpha'], second['release']), (first['version'], '1.1.0', tag))
        self.assertIn(b'v1.1.0', self.cloud.file(PRODUCTION, '/')[0])

    def test_refusals_come_before_any_change(self):
        head = self.repo.head()
        first = ('--attach-domain', DOMAIN)

        def files(path, text='x'):
            return lambda: self.repo.write(path, text)

        cases = {
            "acoz.dev's Worker": (None, ('publish', '--worker', 'acoz-dev', '--commit', head), 'refusing'),
            'an unknown Worker': (None, ('publish', '--worker', 'other', '--commit', head), 'refusing'),
            'the preview Worker': (None, ('publish', '--worker', PREVIEW, '--commit', head), 'refusing'),
            'no Worker': (None, ('publish', '--commit', head), '--worker is required'),
            'another domain': (None, self.publishing('--attach-domain', 'acoz.dev'), 'refusing'),
            'a short commit': (None, ('publish', '--worker', PRODUCTION, '--commit', head[:10], *first), 'full SHA'),
            'an unreadable --release': (None, self.publishing(*first, '--release', 'alpha'), 'PLUGIN-vX.Y.Z'),
            'an unreadable --not-advertised': (None, self.publishing(*first, '--not-advertised', 'site-2027-01'), 'PLUGIN-vX.Y.Z'),
            'an empty --release': (None, self.publishing(*first, '--release', ''), 'empty value'),
            'an empty --release=': (None, self.publishing(*first, '--release='), 'empty value'),
            'an unknown option': (None, self.publishing(*first, '--force'), '--force'),
            'a changed file': (files('README.md'), self.publishing(*first), 'clean'),
            'no token': (lambda: self.program.credential.pop('CLOUDFLARE_API_TOKEN'), self.publishing(*first), "CLOUDFLARE_API_TOKEN isn't set"),
            'no account': (lambda: self.program.credential.pop('CLOUDFLARE_ACCOUNT_ID'), self.publishing(*first), "CLOUDFLARE_ACCOUNT_ID isn't set"),
            'a bad account': (lambda: self.program.credential.update(CLOUDFLARE_ACCOUNT_ID='../x'), self.publishing(*first), "isn't an account ID"),
            'GitHub unreadable': (lambda: setattr(self, 'github_status', 403), self.publishing(*first), 'run this again after 00:00 UTC'),
            'behind main': (lambda: setattr(self.program, 'main_tip', lambda: 'b' * 40), self.publishing(*first), "main's tip"),
            'domain held by another': (lambda: self.cloud.domains.append({'id': 'ff66', 'hostname': DOMAIN, 'service': 'acoz-dev', 'zone_name': ZONE, 'zone_id': ZONE_ID}),
                                       self.publishing(*first), 'another Worker'),
            'no zone': (lambda: self.cloud.domains.clear(), self.publishing(*first), 'cannot find the acoz.dev zone'),
        }
        for name, (change, args, words) in cases.items():
            with self.subTest(name):
                self.world()
                if change:
                    change()
                self.fails(*args, words=words)
                self.assertEqual(self.cloud.changes, [])
                self.repo.git('checkout', '-q', '--', '.')
                self.repo.git('clean', '-fdq')
        self.world()
        self.repo.write('.git/info/exclude', '*.tmp')
        for path in ('site/page/x.tmp', 'site/product_page/x.tmp', 'bin/x.tmp'):
            self.repo.write(path, 'x')
            self.fails(*self.publishing(*first), words=('ignored', path))
            (self.repo.root / path).unlink()
        self.assertEqual(self.cloud.changes, [])

    def test_every_command_that_compares_needs_a_clean_checkout(self):
        self.first_publish()
        before = len(self.cloud.changes)
        self.repo.write('README.md', 'changed')
        for args in (('verify',), ('preview', '--worker', PREVIEW), ('rollback', '--worker', PRODUCTION, '--version', self.cloud.actives[PRODUCTION])):
            self.fails(*args, words='clean')
        self.assertEqual(len(self.cloud.changes), before)

    def test_receipts_are_new_files_outside_the_checkout(self):
        with self.assertRaisesRegex(program.Usage, '--receipt is required'):
            self.program.run(self.publishing())
        with self.assertRaisesRegex(Problem, 'outside'):
            self.program.run(self.publishing('--receipt', str(self.repo.root / 'receipt.json')))
        old = self.folder / 'old.json'
        old.write_text('kept')
        for path in (old, self.folder / 'missing/receipt.json'):
            with self.assertRaisesRegex(Problem, 'new file'):
                self.program.run(self.publishing('--receipt', str(path)))
        self.assertEqual(old.read_text(), 'kept')

    def test_a_failed_publish_says_what_is_live(self):
        first, commit = self.first_publish(), self.repo.head()
        self.reword()
        self.cloud.refuse = DEPLOY
        receipt, _ = self.fails(*self.publishing(), words='10000')
        self.assertEqual((receipt['deployed'], receipt['state'], self.cloud.actives[PRODUCTION]), ('no', 'failed', first['version']))
        self.cloud.refuse = ''
        self.instead('/', lambda page: b'another page')
        receipt, _ = self.fails(*self.publishing(), words=('no release is finished', f'from a checkout of commit {commit}', f"rollback --worker {PRODUCTION} --version {first['version']}"))
        self.assertEqual((receipt['deployed'], receipt['previous_version']), ('yes', first['version']))
        self.assertNotIn('shows', receipt)
        # Then the same publish again, which uploads nothing and gives the receipt a release needs.
        self.cloud.on_serve, before = None, len(self.cloud.changes)
        receipt = self.ok(*self.publishing('--release', 'alpha-v1.0.0'))
        self.assertEqual((receipt['deployed'], receipt['release'], receipt['shows']['alpha'], len(self.cloud.changes)), ('no', 'alpha-v1.0.0', '1.0.0', before))

    def test_someone_elses_deploy_is_kept(self):
        self.first_publish()
        self.reword()
        upload = Cloudflare.upload

        def meanwhile(client, files, commit):
            made = upload(client, files, commit)
            self.cloud.actives[PRODUCTION] = 'cafe'
            self.cloud.versions['cafe'] = self.cloud.versions[made]
            return made
        with unittest.mock.patch.object(Cloudflare, 'upload', meanwhile):
            receipt, _ = self.fails(*self.publishing(), words='someone else deployed')
        self.assertEqual((receipt['deployed'], self.cloud.actives[PRODUCTION]), ('no', 'cafe'))


class ReleaseMatchTests(World):
    def test_what_does_not_match(self):
        self.first_publish()
        kept, before = list(self.github), len(self.cloud.changes)
        for name, change, words in (
                ('not published', lambda: self.github.pop(), 'no published release alpha-v1.0.0'),
                ('still a draft', lambda: self.github.append({**self.github.pop(), 'draft': True}), 'no published release alpha-v1.0.0'),
                ('a prerelease', lambda: self.github.append({**self.github.pop(), 'prerelease': True}), 'no published release alpha-v1.0.0'),
                ('higher than advertised', lambda: self.publish_on_github('alpha-v1.10.0'), ('alpha 1.10.0 is published', 'has 1.0.0', 'pointer PR')),
                ("a plugin's first release", lambda: self.publish_on_github('gamma-v0.1.0'), ('gamma 0.1.0 is published', "doesn't have this plugin", 'pointer PR')),
                ('an unreadable tag', lambda: self.publish_on_github('site-2027-01'), ("'site-2027-01'", 'plugins only')),
                ('a version with a suffix', lambda: self.publish_on_github('alpha-v1.1.0-rc1'), "'alpha-v1.1.0-rc1'"),
                ('GitHub down', lambda: setattr(self, 'github_status', 500), "cannot read GitHub's releases")):
            with self.subTest(name):
                self.github, self.github_status = [dict(one) for one in kept], 200
                change()
                self.fails('verify', words=words)
                self.fails(*self.publishing(), words=words)
        self.assertEqual(len(self.cloud.changes), before)
        self.github, self.github_status = [dict(one) for one in kept], 200
        with self.assertRaisesRegex(releases.Mismatch, 'alpha 1.10.0'):  # Numbers, not text.
            releases.compare({'alpha': '1.9.0'}, {('alpha', '1.9.0'), ('alpha', '1.10.0')})
        releases.compare({'alpha': '1.10.0'}, {('alpha', '1.9.0'), ('alpha', '1.10.0')})
        self.publish_on_github('alpha-v0.9.0')
        self.publish_on_github('site-2027-01', draft=True)
        self.publish_on_github('alpha-v2.0.0-rc1', prerelease=True)
        self.ok('verify')

    def test_release_ties_the_run_to_one_the_page_shows(self):
        self.first_publish()
        before = len(self.cloud.changes)
        for tag in ('alpha-v0.9.0', 'alpha-v1.1.0', 'gamma-v1.0.0'):
            self.fails('verify', '--release', tag, words=tag)
            self.fails(*self.publishing('--release', tag), words=tag)
        self.assertEqual(len(self.cloud.changes), before)
        self.ok('verify', '--release', 'alpha-v1.0.0')

    def test_a_release_left_out_is_never_called_shown(self):
        self.first_publish()
        self.publish_on_github('alpha-v1.1.0', 'alpha-v1.2.0', 'gamma-v0.1.0')
        leave = ('--not-advertised', 'alpha-v1.1.0', '--not-advertised', 'gamma-v0.1.0')
        self.fails(*self.publishing(*leave), words='alpha 1.2.0')
        self.said.clear()
        receipt = self.ok(*self.publishing(*leave, '--not-advertised', 'alpha-v1.2.0'))
        self.assertEqual(receipt['shows'], {'alpha': '1.0.0', 'beta': '1.0.0'})
        self.assertEqual(receipt['not_shown_and_not_finished'], ['alpha-v1.1.0', 'alpha-v1.2.0', 'gamma-v0.1.0'])
        for tag in receipt['not_shown_and_not_finished']:
            self.assertIn(f'NOT shown and NOT finished: {tag}', self.said)
        self.fails('verify', *leave, '--not-advertised', 'alpha-v1.2.0', '--release', 'gamma-v0.1.0', words='cannot be both')
        self.fails('verify', *leave, '--not-advertised', 'alpha-v1.2.0', '--release', 'alpha-v1.3.0', words='alpha-v1.3.0')

    def test_what_cannot_be_left_out(self):
        self.first_publish()
        self.publish_on_github('alpha-v0.9.0')
        for tag, words in (('alpha-v1.1.0', 'no such published release'), ('delta-v1.0.0', 'no such published release'), ('alpha-v1.0.0', 'needs no exception'), ('alpha-v0.9.0', 'needs no exception')):
            self.fails('verify', '--not-advertised', tag, words=(tag, words))

    def test_every_page_of_the_list_is_read(self):
        entries = [{'tag_name': f'alpha-v1.0.{number}', 'draft': False, 'prerelease': False} for number in range(150)]

        def github(method, path, headers, raw):
            return 200, {}, json.dumps(entries[:100] if path.endswith('&page=1') else entries[100:]).encode()
        self.assertEqual(len(releases.read_published(server(self, github))), 150)
        for body in (b'{}', b'[{}]', b'no', b'[{"tag_name": "a-v1.0.0", "draft": 0, "prerelease": false}]'):
            with self.assertRaisesRegex(Problem, 'unexpected answer'):
                releases.read_published(server(self, lambda *request: (200, {}, body)))


class LiveCheckTests(World):
    def test_it_catches(self):
        self.first_publish()
        font = next(path for path in self.cloud.versions[self.cloud.actives[PRODUCTION]]['files'] if path.endswith('.woff2'))

        def typed(worker, path, headers):
            return (200, {'Content-Type': 'text/plain'}, self.cloud.file(worker, path)[0]) if path == '/favicon.svg' else None

        def hidden(value):
            def serve(worker, path, headers):
                data, kind = self.cloud.file(worker, path)
                return 200 if path != '/no-such-page' else 404, {'Content-Type': kind, 'X-Robots-Tag': value}, data
            return serve

        for name, change, words in (
                ('a font', lambda: self.instead(font, one_byte), f"{font} isn't this build's"),
                ('the stylesheet', lambda: self.instead('/quickstop.css', one_byte), "/quickstop.css isn't this build's"),
                ('the share card', lambda: self.instead('/quickstop/social.png', one_byte), "social.png isn't this build's"),
                ("only Cloudflare's robots.txt", lambda: self.instead('/robots.txt', lambda data: b'# Rules\n'), "/robots.txt doesn't hold this build's"),
                ('a missing page that says 200', lambda: self.instead('/no-such-page', bytes, 200), '/no-such-page: HTTP 200, not 404'),
                ('a missing file', lambda: self.instead('/favicon.svg', bytes, 404), '/favicon.svg: HTTP 404'),
                ('another content type', lambda: setattr(self.cloud, 'on_serve', typed), 'the content type is'),
                *((f'{value} on the real page', lambda value=value: setattr(self.cloud, 'on_serve', hidden(value)), 'X-Robots-Tag')
                  for value in ('noindex', 'NOINDEX', 'noindex, nofollow', 'none', 'googlebot: noindex')),
                ('http that serves the page', lambda: setattr(self, 'on_http', (200, {}, b'')), "http doesn't redirect"),
                ('http that goes elsewhere', lambda: setattr(self, 'on_http', (301, {'Location': 'https://example.com/'}, b'')), "http doesn't redirect")):
            with self.subTest(name):
                self.cloud.on_serve = self.on_http = None
                change()
                self.fails('verify', words=("isn't this build after", words))
        self.cloud.on_serve = self.on_http = None
        self.ok('verify')

    def test_cloudflares_script_on_any_html_answer(self):
        """Cloudflare chooses which requests get its script, so every comparison allows it, there or not."""
        count = [0]

        def every_other(headers):
            count[0] += 1
            return count[0] % 2 == 0
        for name, tagged in (('without Accept', lambda headers: not headers.get('Accept')), ('a browser only', lambda headers: 'text/html' in headers.get('Accept', '')),
                             ('every other', every_other), ('every request', lambda headers: True), ('no request', lambda headers: False), ('as the zone did', tagged_as_live)):
            with self.subTest(name):
                self.world()
                self.cloud.tagged = tagged
                first = self.first_publish()
                self.assertEqual('analytics_script' in first, name != 'no request')
                self.ok('verify')
                before = len(self.cloud.changes)
                self.assertEqual(self.ok(*self.publishing())['deployed'], 'no')
                self.ok('rollback', '--worker', PRODUCTION, '--version', first['version'])
                self.repo.write('README.md', name)
                self.repo.commit()
                self.assertEqual(self.ok(*self.publishing())['deployed'], 'no')
                self.assertEqual(len(self.cloud.changes), before)

    def test_only_one_script_and_only_in_html(self):
        self.first_publish()
        self.cloud.tagged = lambda headers: False
        other = b'<script src="https://example.com/x.js"></script>'
        for path, status in (('/', 200), ('/no-such-page', 404)):
            for text in (ANALYTICS + ANALYTICS, other, other + ANALYTICS, ANALYTICS + other):
                self.instead(path, added(text), status)
                self.fails('verify', words=f"{path} isn't this build's")
        for path in ('/quickstop.css', '/sitemap.xml', '/favicon.svg'):
            self.instead(path, lambda data: data + ANALYTICS)
            self.fails('verify', words=f"{path} isn't this build's")
        # Each comparison refuses by itself: the first request, the browser's, and a repeated one.
        site = build.build(self.repo.root)
        for time_, words in ((2, 'a browser gets another page'), (3, 'in a row got another page')):
            self.instead('/', added(ANALYTICS + ANALYTICS), times=(time_,))
            with self.assertRaisesRegex(live.Wrong, words):
                live.Live(self.program.production, self.program.lookup).check(site.files)
        # Nor in another file that has the place for it.
        self.instead('/quickstop.css', lambda data: b'x' + ANALYTICS + b'</body>')
        with self.assertRaisesRegex(live.Wrong, "/quickstop.css isn't this build's"):
            live.Live(self.program.production, self.program.lookup).check({**site.files, '/quickstop.css': b'x</body>'})
        # The preview's address is outside the zone, so nothing is allowed there.
        self.cloud.on_serve = None
        self.ok('preview', '--worker', PREVIEW)
        self.instead('/', added(ANALYTICS), worker=PREVIEW)
        with self.assertRaisesRegex(live.Wrong, "/ isn't this build's"):
            live.Live(live.Target(self.preview_url, preview=True), None).check(site.files)
        self.instead('/robots.txt', lambda data: b'# Rules\n' + data, worker=PREVIEW)
        with self.assertRaisesRegex(live.Wrong, "/robots.txt isn't this build's"):
            live.Live(live.Target(self.preview_url, preview=True), None).check(site.files)

    def test_the_scripts_form(self):
        page, tag = b'<body><p>Page</p>\n  </body>\n</html>\n', ANALYTICS
        self.assertEqual(live.without_analytics(added(tag)(page)), (page, tag.decode().strip()))
        self.assertEqual(live.without_analytics(page), (page, ''))
        name = re.search(rb'beacon\.min\.js/(\w+)', tag).group(1)
        for what, bad in {
                'twice': tag + tag, 'another host': tag.replace(b'insights.com', b'insights.com.example'), 'another file': tag.replace(b'beacon.min.js', b'other.js'),
                'dots': tag.replace(name, b'..'), 'escaped dots': tag.replace(name, b'%2e%2e'), 'a query': tag.replace(name, name + b'?x=1'), 'a deeper path': tag.replace(name, name + b'/x'),
                'two sources': tag.replace(b' src=', b' src="https://example.com/x.js" src='), 'another attribute': tag.replace(b' crossorigin=', b' onload="x()" crossorigin='),
                'no integrity': re.sub(rb' integrity="[^"]*"', b'', tag), 'content': tag.replace(b'></script>', b'>x()</script>'),
                'a quote in the options': tag.replace(b'"r":1', b'"r":1}\' onload=\'x()'), 'no newline': tag.strip(), 'text after it': tag + b' '}.items():
            with self.subTest(what):
                self.assertNotEqual(bad, tag)
                self.assertNotEqual(live.without_analytics(added(bad)(page))[0], page)
        elsewhere = page.replace(b'<p>', tag + b'<p>')
        self.assertEqual(live.without_analytics(elsewhere), (elsewhere, ''))

    def test_each_request_names_the_tool_and_opens_a_connection(self):
        seen = []

        def answer(method, path, headers, raw):
            seen.append((headers['User-Agent'], headers['Connection']))
            return 200, {}, b'page'
        address = server(self, answer)
        for headers in (None, live.BROWSER):
            self.assertEqual(web.request('GET', address + '/', headers).body, b'page')
        for agent, connection in seen:
            self.assertIn('quickstop-product-page', agent)
            self.assertNotIn('Python-urllib', agent)
            self.assertEqual(connection, 'close')

    def test_an_answer_cut_off_is_no_answer(self):
        listener = socket.create_server(('127.0.0.1', 0))
        self.addCleanup(listener.close)

        def once():
            connection, _ = listener.accept()
            connection.recv(4096)
            connection.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\npage')
            connection.close()
        threading.Thread(target=once, daemon=True).start()
        with self.assertRaises(web.NoAnswer):
            web.request('GET', f'http://127.0.0.1:{listener.getsockname()[1]}/')


    def test_an_answer_too_large_or_too_slow_is_no_answer(self):
        address = server(self, lambda *request: (200, {}, b'page'))
        clock = unittest.mock.Mock(monotonic=unittest.mock.Mock(side_effect=[0, 31]))
        for name, value in (('MAX_ANSWER', 3), ('time', clock)):
            with self.subTest(name), unittest.mock.patch.object(web, name, value), self.assertRaisesRegex(web.NoAnswer, 'too large or too slow'):
                web.request('GET', address + '/')


class RoundTests(World):
    """With the real number of rounds and samples."""

    rounds, samples = program.GOOD_ROUNDS, live.SAMPLES

    def test_old_answers_hold_the_pass_back(self):
        """For about a minute some requests still get the version before. One such answer starts the count again."""
        self.assertGreaterEqual((self.rounds - 1) * program.ROUND_EVERY, 75)
        self.first_publish()
        count, until, self.waits = [0], [6], 0

        def stale(worker, path, headers):
            if path != '/' or self.waits >= until[0]:
                return None
            count[0] += 1
            return (200, {'Content-Type': 'text/html'}, b'the version before') if count[0] % 20 == 0 else None
        self.cloud.on_serve = stale
        self.ok('verify')
        self.assertEqual(self.waits, 6 + self.rounds - 1)
        until[0] = 1 << 30
        self.fails('verify', words='got another page')

    def test_a_bad_round_starts_the_count_again(self):
        self.first_publish()
        self.cloud.on_serve = lambda *request: (200, {}, b'the version before') if self.waits == 5 else None
        self.waits = 0
        self.ok('verify')
        self.assertEqual(self.waits, 5 + self.rounds)

    def test_time_counts_not_rounds(self):
        self.first_publish()
        self.instead('/', lambda page: b'another page')
        self.waits, self.slow = 0, 60.0
        self.fails('verify', words="isn't this build after")
        self.assertLessEqual(self.waits, 2)


class NewAddressTests(World):
    def test_a_first_publish_cut_off_before_the_certificate(self):
        """An address without its certificate gives no answer: connections break."""
        ready = [False]

        def serve(worker, path, headers):
            if not ready[0]:
                raise Cut
        self.cloud.on_serve = serve

        def stop():
            raise Stopped('stopped by a signal')
        self.on_wait = stop
        receipt, raised = self.do(*self.publishing('--attach-domain', DOMAIN))
        self.assertIsInstance(raised, Stopped)
        self.assertEqual((receipt['deployed'], receipt['state']), ('yes', 'failed'))
        before, self.waits = len(self.cloud.changes), 0

        def wait():
            ready[0] = self.waits * program.ROUND_EVERY > self.program.wait_live + 50
        self.on_wait = wait
        receipt = self.ok(*self.publishing())
        self.assertEqual((receipt['deployed'], len(self.cloud.changes)), ('no', before))
        # Once it has answered, a wrong page gets only the usual wait.
        self.on_wait = None
        self.instead('/', lambda page: b'another page')
        self.fails(*self.publishing(), words="isn't this build after 100 s")
        ready[0], self.cloud.on_serve = False, serve
        self.fails(*self.publishing(), words=('take it down', 'detach-domain', 'after 400 s'))

    def test_a_new_commit_is_published_while_the_address_is_silent(self):
        first = self.first_publish()
        self.reword()

        def cut(*request):
            raise Cut
        self.cloud.on_serve = cut

        def back():
            self.cloud.on_serve = None
        self.on_wait = back
        receipt = self.ok(*self.publishing())
        self.assertEqual((receipt['deployed'], receipt['previous_version']), ('yes', first['version']))
        self.assertIn(b'Reworded.', self.cloud.file(PRODUCTION, '/')[0])

    def test_a_working_address_that_goes_silent_gets_the_usual_wait(self):
        self.first_publish()
        self.reword()

        def silent():
            def cut(*request):
                raise Cut
            self.cloud.on_serve = cut
        self.cloud.on_done = silent
        self.fails(*self.publishing(), words='after 100 s')

    def test_a_new_address_is_not_asked_for_at_once(self):
        """Public DNS remembers a missing name too."""
        self.first_asked = []

        def lookup(name):
            self.first_asked.append(self.clock)
            return ['127.0.0.1']
        self.program.lookup = lookup
        self.first_publish()
        self.assertGreaterEqual(self.first_asked[0], 60)

    def test_this_computer_is_not_asked_before_public_dns_has_the_name(self):
        asked = []
        request = web.request
        address = self.program.production.https

        def seen(method, url, *args, **kwargs):
            if url.startswith(address):
                asked.append(self.waits)
            return request(method, url, *args, **kwargs)
        self.dns = []

        def wait():
            self.dns = ['127.0.0.1'] if self.waits > 4 else []
        self.on_wait = wait
        with unittest.mock.patch.object(web, 'request', seen):
            self.first_publish()
        self.assertGreater(min(asked), 4)
        self.assertEqual(set(self.asked), {DOMAIN})

        def down(name):
            raise web.NoAnswer('no answer')
        self.program.lookup, asked[:] = down, []
        with unittest.mock.patch.object(web, 'request', seen):
            self.fails('verify', words='public DNS')
        self.assertEqual(asked, [])

    def test_a_computer_that_remembers_no_such_host(self):
        self.first_publish()
        port = self.program.production.https.rsplit(':', 1)[1]
        target = live.Target(f'http://quickstop.invalid:{port}')
        reader = live.Live(target, lambda name: ['127.0.0.1'])
        self.assertEqual(reader.get(target.https + '/').status, 200)
        with self.assertRaises(web.NoSuchHost):
            live.Live(live.Target(target.https, preview=True), None).get(target.https + '/')

    def test_public_dns_answers(self):
        for body, wanted in (({'Status': 0, 'Answer': [{'type': 5, 'data': 'x.'}, {'type': 1, 'data': '192.0.2.1'}]}, ['192.0.2.1']), ({'Status': 3}, []), ({'Status': 0}, [])):
            self.assertEqual(web.public_addresses('x.test', server(self, lambda *request: (200, {}, json.dumps(body).encode()))), wanted)
        for status, body in ((200, b'{"Status": 2}'), (200, b'no'), (500, b'{"Status": 0}')):
            with self.assertRaises(web.NoAnswer):
                web.public_addresses('x.test', server(self, lambda *request: (status, {}, body)))


class StopTests(World):
    def test_a_lost_answer_after_the_version_took_over(self):
        first, commit = self.first_publish(), self.repo.head()
        self.reword()
        way = f"from a checkout of commit {commit}: bin/product-page rollback --worker {PRODUCTION} --version {first['version']}"

        def cut():
            raise Cut
        self.cloud.on_done = cut
        receipt, _ = self.fails(*self.publishing(), words=('is deployed', way))
        self.assertEqual((receipt['deployed'], receipt['previous_version']), ('yes', first['version']))
        self.repo.git('checkout', '-q', commit)
        receipt, _ = self.fails('rollback', '--worker', PRODUCTION, '--version', first['version'], words='is deployed')
        self.assertEqual(receipt['deployed'], 'yes')
        self.repo.git('checkout', '-q', 'main')

        def gone():
            self.cloud.gone = True
            raise Cut
        self.cloud.on_done = gone
        receipt, _ = self.fails(*self.publishing(), words=('may be deployed', way))
        self.assertEqual(receipt['deployed'], 'unknown')

    def test_an_error_answer_to_the_deploy(self):
        """With and without the version taking over."""
        first = self.first_publish()
        self.reword()
        call = Cloudflare.call
        for status, applied, deployed in ((409, True, 'yes'), (409, False, 'no'), (502, True, 'yes'), (502, False, 'unknown')):
            def refused(client, what, method, path, *args, **kwargs):
                if (method, path) != ('POST', f'scripts/{PRODUCTION}/deployments'):
                    return call(client, what, method, path, *args, **kwargs)
                if applied:
                    call(client, what, method, path, *args, **kwargs)
                raise Refused(what, status, [1], 'an error')
            with self.subTest(status=status, applied=applied):
                self.cloud.actives[PRODUCTION] = first['version']
                with unittest.mock.patch.object(Cloudflare, 'call', refused):
                    receipt, _ = self.fails(*self.publishing(), words=f'HTTP {status}')
                self.assertEqual((receipt['deployed'], self.cloud.actives[PRODUCTION] == receipt['version']), (deployed, applied))

    def test_a_stop_while_the_receipt_is_written_keeps_the_last_one(self):
        replace = program.os.replace

        def stopping(source, target):
            if '"state": "done"' in Path(source).read_text():
                raise Stopped('stopped by a signal')
            replace(source, target)
        with unittest.mock.patch.object(program.os, 'replace', stopping):
            receipt, raised = self.do(*self.publishing('--attach-domain', DOMAIN))
        self.assertIsInstance(raised, Stopped)
        self.assertEqual((receipt['deployed'], receipt['version']), ('yes', self.cloud.actives[PRODUCTION]))
        self.assertEqual([path.name for path in self.folder.glob('receipt-*')], ['receipt-1.json'])

    def test_a_stop_at_each_stage(self):
        """Whatever request it lands on, the receipt says truly whether the new version took over."""
        first = self.first_publish()
        self.reword()
        call, seen = Cloudflare.call, []
        for after in (False, True):
            stage = 0
            while True:
                count = [0]

                def stopping(client, what, method, path, *args, **kwargs):
                    count[0] += 1
                    mine = count[0] == stage + 1
                    if mine:
                        seen.append((after, method, path))
                        if not after:
                            raise Stopped('stopped by a signal')
                    result = call(client, what, method, path, *args, **kwargs)
                    if mine:
                        raise Stopped('stopped by a signal')
                    return result
                self.cloud.actives[PRODUCTION] = first['version']
                with unittest.mock.patch.object(Cloudflare, 'call', stopping):
                    receipt, raised = self.do(*self.publishing())
                if raised is None:
                    break
                self.assertIsInstance(raised, Stopped)
                self.assertEqual(receipt['state'], 'failed')
                switched = self.cloud.actives[PRODUCTION] != first['version']
                self.assertIn((receipt['deployed'], switched), (('no', False), ('unknown', False), ('yes', True)), seen[-1])
                stage += 1
            self.assertGreater(stage, 6)
        self.assertIn((True, 'POST', f'scripts/{PRODUCTION}/deployments'), seen)


class RollbackTests(World):
    def test_back_past_a_release(self):
        first, commit = self.first_publish(), self.repo.head()
        self.next_release()
        second = self.ok(*self.publishing())
        back = ('rollback', '--worker', PRODUCTION, '--version', first['version'])
        self.fails(*back, words='check that commit out')
        self.fails('rollback', '--worker', 'acoz-dev', '--version', first['version'], words='refusing')
        self.fails('rollback', '--worker', PRODUCTION, '--version', '../x', words="isn't a version ID")
        self.assertEqual(self.cloud.actives[PRODUCTION], second['version'])
        self.repo.git('checkout', '-q', commit)
        receipt, raised = self.fails(*back, words='alpha 1.1.0')
        self.assertIsInstance(raised, program.Unfinished)
        self.assertEqual((receipt['state'], receipt['shows']['alpha'], self.cloud.actives[PRODUCTION]), ('release unfinished', '1.0.0', first['version']))
        self.assertIn('alpha 1.1.0', receipt['not_shown_and_not_finished'][0])
        self.github_status = 500
        receipt, raised = self.fails(*back, words=("couldn't be checked", "cannot read GitHub's releases"))
        self.assertNotIsInstance(raised, program.Unfinished)
        self.assertEqual(receipt['state'], 'failed')

    def test_a_preview_reads_no_release_and_touches_nothing_else(self):
        for worker in (PRODUCTION, 'acoz-dev', 'other', ''):
            self.fails('preview', '--worker', worker, words='--worker is required' if not worker else 'refusing')
        self.assertEqual(self.cloud.changes, [])
        first, commit = self.ok('preview', '--worker', PREVIEW), self.repo.head()
        before = len(self.cloud.changes)
        self.assertEqual(self.ok('preview', '--worker', PREVIEW)['deployed'], 'no')
        self.assertEqual(len(self.cloud.changes), before)
        self.reword()
        self.ok('preview', '--worker', PREVIEW)
        self.repo.git('checkout', '-q', commit)
        back = ('rollback', '--worker', PREVIEW, '--version', first['version'])
        self.ok(*back)
        host = self.preview_url.split('://')[1]
        self.cloud.on_serve = lambda *request: (200, {'Content-Type': f'text/html; from={host}'}, b'')
        receipt, raised = self.fails(*back, words='from=PREVIEW')
        self.assertNotIn(host, json.dumps(receipt) + str(raised))
        self.assertEqual((self.github_reads, len(self.cloud.domains), PRODUCTION in self.cloud.workers), (0, 1, False))

    def test_detach_domain(self):
        self.first_publish()
        with unittest.mock.patch.object(Cloudflare, 'detach', lambda *args: None):
            self.fails('detach-domain', '--worker', PRODUCTION, '--domain', DOMAIN, words='still lists')
        before = len(self.cloud.changes)
        for worker, domain in (('acoz-dev', DOMAIN), ('other', DOMAIN), (PREVIEW, DOMAIN), (PRODUCTION, 'acoz.dev'), (PRODUCTION, f'www.{DOMAIN}'), (PRODUCTION, '')):
            self.fails('detach-domain', '--worker', worker, '--domain', domain, words='refusing')
        self.assertEqual(len(self.cloud.changes), before)
        right = ('detach-domain', '--worker', PRODUCTION, '--domain', DOMAIN)
        ours = next(one for one in self.cloud.domains if one['hostname'] == DOMAIN)
        ours['service'] = 'acoz-dev'
        self.fails(*right, words='another Worker')
        self.assertEqual(len(self.cloud.changes), before)
        ours['service'] = PRODUCTION
        self.ok(*right)
        self.assertEqual([one['hostname'] for one in self.cloud.domains], ['acoz.dev'])
        self.ok(*right)


class TargetTests(unittest.TestCase):
    """The second target check. Each request here goes straight to the client, past the commands."""

    def setUp(self):
        self.cloud = FakeCloudflare(self)

    def client(self, worker, account=ACCOUNT):
        return Cloudflare(account, TOKEN, worker, self.cloud.api)

    def test_the_two_workers_are_made_as_planned(self):
        files = build.build(REPO).files
        for worker in (PREVIEW, PRODUCTION):
            client, before, told = self.client(worker), len(self.cloud.changes), []
            client.ensure_worker()
            client.ensure_worker()
            self.assertEqual(len(self.cloud.changes), before + 1)
            version = client.upload(files, 'a' * 40)
            self.assertNotIn(worker, self.cloud.actives, 'an upload alone went live')
            client.deploy(version, '', 'test', told.append)
            self.assertEqual((client.active(), client.commit_of(version), told), (version, 'a' * 40, ['unknown', 'yes']))
            held = self.cloud.versions[version]
            self.assertEqual(held['files'], {path: (data, build.content_type(path)) for path, data in files.items()})
            self.assertEqual('modules' in held['body'], worker == PREVIEW)
            self.assertNotIn('main_module', held['body'])
            self.assertEqual(held['body']['assets']['config']['not_found_handling'], '404-page')
            self.assertEqual(self.cloud.workers[worker]['subdomain'], {'enabled': worker == PREVIEW, 'previews_enabled': False})
        self.cloud.workers[PRODUCTION]['subdomain']['enabled'] = True
        with self.assertRaisesRegex(Problem, "aren't the planned ones"):
            self.client(PRODUCTION).ensure_worker()
        self.cloud.workers[PRODUCTION] = {**self.cloud.workers[PRODUCTION], 'name': 'acoz-dev', 'subdomain': {'enabled': False, 'previews_enabled': False}}
        with self.assertRaisesRegex(Problem, "aren't the planned ones"):
            self.client(PRODUCTION).ensure_worker()
        split = {'deployments': [{'versions': [{'version_id': 'a', 'percentage': 50}, {'version_id': 'b', 'percentage': 50}]}]}
        with unittest.mock.patch.object(Cloudflare, 'call', lambda *args: split), self.assertRaisesRegex(Problem, 'split'):
            self.client(PRODUCTION).active()

    def test_an_upload_cloudflare_does_not_finish(self):
        files, call = build.build(REPO).files, Cloudflare.call
        client = self.client(PREVIEW)
        client.ensure_worker()
        for path, answer, words in (
                ('assets-upload-session', {}, 'gave no upload token'), ('assets-upload-session', {'jwt': 'upload-token', 'buckets': [['f' * 32]]}, "isn't in this build"),
                ('assets/upload?base64=true', {}, "didn't confirm"), ('versions', {'id': '../x'}, 'unexpected answer')):
            def changed(client, what, method, asked, *args, **kwargs):
                return answer if asked.endswith(path) else call(client, what, method, asked, *args, **kwargs)
            with self.subTest(words), unittest.mock.patch.object(Cloudflare, 'call', changed), self.assertRaisesRegex(Problem, words):
                client.upload(files, 'a' * 40)
        self.assertEqual(self.cloud.versions, {})

    def test_only_an_answer_that_says_success_counts(self):
        for body in (b'{"success": false, "result": {}}', b'{"result": {}}', b'[]', b'no'):
            client = Cloudflare(ACCOUNT, TOKEN, PRODUCTION, server(self, lambda *request: (200, {}, body)))
            with self.subTest(body), self.assertRaisesRegex(Refused, 'HTTP 200'):
                client.active()

    def test_the_preview_address(self):
        self.assertEqual(self.client(PREVIEW).preview_address(), f'https://{PREVIEW}.example.workers.dev')
        for name in (None, '', 'example.com/x', 'a.b', 'A'):
            with unittest.mock.patch.object(Cloudflare, 'call', lambda *args: {'subdomain': name}), self.assertRaisesRegex(Problem, 'unexpected answer'):
                self.client(PREVIEW).preview_address()

    def test_no_change_leaves_for_another_target(self):
        def create(name, enabled=False, previews=False, **more):
            return {'name': name, 'subdomain': {'enabled': enabled, 'previews_enabled': previews}, **more}

        def domain(**change):
            return {**Cloudflare.attachment(ZONE_ID), **change}
        self.cloud.domains += [
            {'id': 'ab77', 'hostname': f'www.{DOMAIN}', 'service': PRODUCTION, 'zone_id': ZONE_ID, 'zone_name': ZONE},
            {'id': 'dd44', 'hostname': DOMAIN, 'service': 'acoz-dev', 'zone_id': ZONE_ID, 'zone_name': ZONE},
            {'id': 'ee55', 'hostname': DOMAIN, 'service': PRODUCTION, 'zone_id': ZONE_ID, 'zone_name': ZONE}]
        cases = [
            (PRODUCTION, 'POST', 'workers', create(PRODUCTION, enabled=True)), (PRODUCTION, 'POST', 'workers', create(PRODUCTION, previews=True)),
            (PRODUCTION, 'POST', 'workers', {'name': PRODUCTION}), (PRODUCTION, 'POST', 'workers', create(PRODUCTION, tags=['x'])), (PRODUCTION, 'POST', 'workers', None),
            (PRODUCTION, 'POST', 'workers', b'{"name":"acoz-dev",' + json.dumps(create(PRODUCTION)).encode()[1:]),
            (PRODUCTION, 'DELETE', f'scripts/{PRODUCTION}', None), (PRODUCTION, 'PUT', f'scripts/{PRODUCTION}', {}), (PRODUCTION, 'PATCH', f'workers/{PRODUCTION}', {}),
            (PRODUCTION, 'POST', f'scripts/{PRODUCTION}/../acoz-dev/deployments', {}), (PRODUCTION, 'POST', f'scripts/{PRODUCTION}%2f..%2facoz-dev/deployments', {}),
            (PRODUCTION, 'POST', '../../../accounts/other/workers/workers', {}), (PRODUCTION, 'POST', f'workers/{PRODUCTION}/versions?deploy=true', {}),
            (PRODUCTION, 'GET', '../tokens', None), (PRODUCTION, 'POST', 'assets/upload?base64=true', b''),
            (PRODUCTION, 'PUT', 'domains', domain(hostname='acoz.dev')), (PRODUCTION, 'PUT', 'domains', domain(hostname=f'www.{DOMAIN}')), (PRODUCTION, 'PUT', 'domains', domain(service='acoz-dev')),
            (PRODUCTION, 'PUT', 'domains', domain(zone_name='example.com')), (PRODUCTION, 'PUT', 'domains', domain(zone_id='../x')), (PRODUCTION, 'PUT', 'domains', domain(override_existing_origin=True)),
            (PRODUCTION, 'PUT', 'domains', domain(override_existing_dns_record=True)), (PREVIEW, 'PUT', 'domains', domain()),
            (PRODUCTION, 'DELETE', 'domains/aa11', None), (PRODUCTION, 'DELETE', 'domains/ab77', None), (PRODUCTION, 'DELETE', 'domains/dd44', None), (PREVIEW, 'DELETE', 'domains/ee55', None),
            (PRODUCTION, 'DELETE', 'domains/', None), ('acoz-dev', 'POST', 'scripts/acoz-dev/deployments', {}), ('', 'POST', 'scripts//deployments', {})]
        for own in (PRODUCTION, PREVIEW):
            for other in {'acoz-dev', 'mandalore-page', PRODUCTION, PREVIEW} - {own}:
                cases += [(own, 'POST', 'workers', create(other, enabled=own == PREVIEW)), (own, 'POST', f'scripts/{other}/assets-upload-session', {}),
                          (own, 'POST', f'workers/{other}/versions', {}), (own, 'POST', f'scripts/{other}/deployments', {})]
        for worker, method, call, body in cases:
            with self.subTest(worker=worker, method=method, call=call, body=body), self.assertRaisesRegex(Problem, 'refused before sending'):
                self.client(worker).call('test', method, call, body)
        with self.assertRaisesRegex(Problem, 'error codes'):
            self.client(PRODUCTION).call('test', 'DELETE', 'domains/cc33')
        self.assertEqual(self.cloud.changes, [])
        self.client(PRODUCTION).detach('ee55')  # The right one is let through.
        self.assertEqual(self.cloud.changes, ['DELETE domains/ee55'])

    def test_no_request_leaves_for_another_host_or_credential(self):
        reached = []

        def answer(method, path, headers, raw):
            reached.append(path)
            return 307, {'Location': path + '/again'}, b''
        other = server(self, answer)
        client = Cloudflare(ACCOUNT, TOKEN, PRODUCTION, other)
        start = f'{other}/accounts/{ACCOUNT}/workers/'
        good = {'Authorization': f'Bearer {TOKEN}'}
        for url, headers in ((f'http://localhost/accounts/{ACCOUNT}/workers/domains', good), (start.replace(ACCOUNT, 'f' * 32) + 'domains', good), (start + 'domains', {}),
                             (start + 'domains', {'Authorization': 'Bearer another'}), (start + 'domains', {**good, 'Host': 'example.com'}), (start + 'domains#x', good), (start + 'domains\r\nX: y', good)):
            with self.subTest(url=url, headers=headers), self.assertRaisesRegex(Problem, 'refused before sending'):
                client.transmit('GET', url, headers)
        with self.assertRaisesRegex(Problem, "the account ID isn't valid"):
            Cloudflare('../x', TOKEN, PRODUCTION, other).active()
        client.uploads.add('upload-token')
        with self.assertRaisesRegex(Problem, 'unexpected options'):
            client.transmit('POST', start + 'assets/upload?base64=false', {'Authorization': 'Bearer upload-token'})
        self.assertEqual(reached, [])
        with self.assertRaisesRegex(Refused, 'HTTP 307'):
            client.active()
        with self.assertRaisesRegex(Problem, 'HTTP 307'):
            releases.read_published(other)
        self.assertEqual(len(reached), 2)

    def test_errors_show_codes_and_no_secret(self):
        self.cloud.refuse = 'POST workers'
        with self.assertRaises(Refused) as refused:
            self.client(PRODUCTION).ensure_worker()
        self.assertIn('HTTP 403, error codes [10000]', str(refused.exception))
        self.cloud.refuse = ''
        client, files = self.client(PRODUCTION), build.build(REPO).files
        client.ensure_worker()
        uploads = []
        for call in ('assets/upload', f'workers/{PRODUCTION}/versions'):  # Sent with one upload token, then holding the other.
            self.cloud.refuse = f'POST {call}'
            with self.assertRaisesRegex(Refused, 'hidden') as upload:
                client.upload(files, 'a' * 40)
            uploads.append(upload)
        self.cloud.gone = True
        with self.assertRaises(web.NoAnswer) as down:
            self.client(PRODUCTION).active()
        with self.assertRaises(Problem) as before:
            self.client(PRODUCTION).call('test', 'POST', 'other')
        for raised in (refused, *uploads, down, before):
            for secret in SECRETS:
                self.assertNotIn(secret, str(raised.exception))


class MainTipTests(Case):
    def test_reads_main_and_refuses_anything_else(self):
        reader = program.Program(self.repo.root, {})
        tip = self.repo.head()
        self.repo.git('tag', 'main', 'HEAD~1')
        self.repo.git('checkout', '-q', '-b', 'other')
        self.repo.commit()
        with unittest.mock.patch.object(program, 'REPOSITORY', str(self.folder / 'origin')):
            with self.assertRaisesRegex(Problem, 'ls-remote failed'):
                reader.main_tip()
            subprocess.run(['git', 'clone', '-q', '--bare', str(self.repo.root), str(self.folder / 'origin.git')], check=True)
            self.assertEqual(reader.main_tip(), tip)
            subprocess.run(['git', '-C', str(self.folder / 'origin.git'), 'update-ref', '-d', 'refs/heads/main'], check=True)
            with self.assertRaisesRegex(Problem, "main's tip"):
                reader.main_tip()


class LauncherTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve()

    def test_no_module_is_loaded_from_outside_and_no_child_gets_the_credential(self):
        """In both stages: under the first python3 on PATH, then under the pinned one."""
        planted = self.folder / 'planted'
        planted.mkdir()
        for name in ('sitecustomize', 'usercustomize', 'argparse', 'json', 'platform', 'http'):
            (planted / f'{name}.py').write_text(f'open({str(self.folder / "loaded")!r}, "a").write({name!r})\n')
        first = self.folder / 'first'
        first.mkdir()
        # The first python3 on PATH claims another version when asked, so the second stage must run too.
        log = self.folder / 'log'
        (first / 'python3').write_text(f'''#!/bin/sh
echo "$* token=$CLOUDFLARE_API_TOKEN path=$PYTHONPATH" >> '{log}'
[ "$1" = "-I" ] && [ "$3" = "-X" ] || {{ echo "0.0.0 /none"; exit 0; }}
script="$5"; shift 5
exec '{sys.executable}' -I -B -X utf8 -c 'import platform, runpy, sys; platform.python_version = lambda: "0.0.0"; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name="__main__")' "$script" "$@"
''')
        (first / 'python3').chmod(0o755)
        environment = {'HOME': str(self.folder), 'PATH': f'{first}:{Path(sys.executable).parent}:/usr/bin:/bin', 'PYTHONPATH': str(planted), 'CLOUDFLARE_API_TOKEN': TOKEN, 'CLOUDFLARE_ACCOUNT_ID': ACCOUNT}
        result = subprocess.run([str(REPO / 'bin/product-page'), 'build', '--output', str(self.folder / 'out')], env=environment, capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertTrue((self.folder / 'out/index.html').is_file())
        self.assertFalse((self.folder / 'loaded').exists())
        lines = log.read_text().splitlines()
        self.assertTrue(lines[0].startswith('-I -B -X utf8 '), lines[0])
        self.assertGreater(len(lines), 1)
        for line in lines[1:]:
            self.assertTrue(line.endswith('token= path='), line)

    def test_the_locale_does_not_change_the_page(self):
        site = build.build(REPO)
        for number, locale in enumerate(('en_US.ISO8859-1', 'C')):
            out = self.folder / str(number)
            subprocess.run([str(REPO / 'bin/product-page'), 'build', '--output', str(out)], env={**os.environ, 'LC_ALL': locale}, check=True, capture_output=True)
            for path, data in site.files.items():
                self.assertEqual((out / path[1:]).read_bytes(), data, (locale, path))

    def test_a_signal_ends_the_one_process_and_the_receipt_says_so(self):
        """Stopped while Cloudflare keeps it waiting."""
        reached, receipt = self.folder / 'reached', self.folder / 'receipt.json'
        (self.folder / 'run.py').write_text(f'''
import os, signal, sys, time
for one in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(one, signal.SIG_DFL)  # A test run in the background starts with some ignored.
sys.path.insert(0, {str(REPO / 'site')!r})
from product_page import program, web
def slow(*args, **kwargs):
    open({str(reached)!r}, 'w').write(str(os.getpid()))
    time.sleep(60)
web.request = slow
program.Program.clean_head = lambda self: 'a' * 40
save = program.Receipt.save
def interrupted(receipt):
    if receipt.finished_at:  # More signals, while the first one's receipt is being written.
        for one in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            os.kill(os.getpid(), one)
    save(receipt)
program.Receipt.save = interrupted
sys.exit(program.main({str(REPO)!r}, sys.argv[1:], {{'CLOUDFLARE_API_TOKEN': {TOKEN!r}, 'CLOUDFLARE_ACCOUNT_ID': {ACCOUNT!r}}}))
''')
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with self.subTest(number):
                for path in (reached, receipt):
                    path.unlink(missing_ok=True)
                started = subprocess.Popen([sys.executable, '-B', str(self.folder / 'run.py'), 'preview', '--worker', PREVIEW, '--receipt', str(receipt)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                self.addCleanup(started.kill)
                until = time.monotonic() + 30
                while not (reached.exists() and reached.read_text()) and time.monotonic() < until:
                    time.sleep(0.02)
                self.assertEqual(int(reached.read_text()), started.pid)
                started.send_signal(number)
                out, err = started.communicate(timeout=20)
                self.assertEqual((started.returncode, 'stopped by a signal' in err, 'Traceback' in err), (1, True, False))
                saved = json.loads(receipt.read_text())
                self.assertEqual((saved['state'], saved['deployed']), ('failed', 'no'))

    def test_exit_status(self):
        for error, status in (('Unfinished', 3), ('Problem', 1), ('Usage', 2)):
            code = f'''
import sys
sys.path.insert(0, {str(REPO / 'site')!r})
from product_page import program
def broken(self, *args): raise program.{error}('why')
program.Program.verify = broken
sys.exit(program.main({str(REPO)!r}, ['verify'], {{}}))
'''
            result = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True)
            self.assertEqual((result.returncode, 'product-page: why' in result.stderr), (status, True), error)

    def test_an_unexpected_error_shows_no_traceback(self):
        code = f'''
import sys
sys.path.insert(0, {str(REPO / 'site')!r})
from product_page import program
def broken(self, *args): raise RuntimeError({TOKEN!r})
program.Program.verify = broken
sys.exit(program.main({str(REPO)!r}, ['verify'], {{}}))
'''
        result = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('unexpected RuntimeError', result.stderr)
        self.assertNotIn(TOKEN, result.stdout + result.stderr)
        self.assertNotIn('Traceback', result.stderr)


if __name__ == '__main__':
    unittest.main()
