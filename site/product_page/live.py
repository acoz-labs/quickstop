"""Compares what an address serves with the build."""
from dataclasses import dataclass
import hashlib
import re

from . import DOMAIN, Problem, web
from .build import content_type

# Cloudflare adds its Web Analytics script to this zone's HTML, the 404 page included, for some
# requests and not for others. It is the one difference allowed between that HTML and the build.
# The host, file name, attributes and place are fixed; Cloudflare changes the rest when it updates it.
ANALYTICS = re.compile(
    rb'<script type="module" src="https://static\.cloudflareinsights\.com/beacon\.min\.js/[A-Za-z0-9]+" '
    rb'integrity="sha512-[A-Za-z0-9+/]+={0,2}" data-cf-beacon=\'\{[^\'<>]*\}\' crossorigin="anonymous"></script>\n\Z')
# As a browser asks, because the answer can depend on it.
BROWSER = {'User-Agent': f'Mozilla/5.0 (compatible; {web.AGENT})', 'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'}
# How often a round asks for the page itself.
SAMPLES = 20


class NotYet(web.NoAnswer):
    """Public DNS doesn't have the address yet, or can't be asked, so this computer must not be."""


class Wrong(Problem):
    """The address doesn't serve this build."""


@dataclass
class Target:
    https: str
    http: str = ''  # The address without TLS; empty for the preview.
    preview: bool = False


def without_analytics(page):
    """Take out one such script right before </body>, with the newline Cloudflare puts after it."""
    end = page.rfind(b'</body>')
    found = ANALYTICS.search(page[:end]) if end >= 0 else None
    if not found:
        return page, ''
    return page[:found.start()] + page[end:], found.group().decode().strip()


class Live:
    """Reads one address, each time on a new connection.

    For about a minute after a deployment Cloudflare answers some connections with the version before
    it, and one kept connection would hide that.
    """

    def __init__(self, target, lookup):
        self.target, self.lookup = target, lookup
        self.addresses, self.around = None, None

    def get(self, url, headers=None):
        # The preview's name exists for as long as the account does.
        if not self.target.preview and not self.addresses:
            try:
                self.addresses = self.lookup(DOMAIN)
            except web.NoAnswer as exc:
                raise NotYet(f'cannot ask public DNS for the address: {exc}') from exc
            if not self.addresses:
                raise NotYet("the address isn't in public DNS yet")
        if not self.around:
            try:
                return web.request('GET', url, headers)
            except web.NoSuchHost:
                if not self.addresses:
                    raise
                self.around = self.addresses[0]  # This computer still remembers that the name didn't exist.
        return web.request('GET', url, headers, connect_to=self.around)

    def answers(self):
        """Whether the address gives any HTTP answer, as it doesn't before its certificate is ready."""
        try:
            self.get(self.target.https + '/')
        except web.NoAnswer:
            return False
        return True

    def check(self, files):
        """Compare the address with the build once. Returns Cloudflare's script as last found, or ''."""
        target, wrong, scripts = self.target, [], ['']

        def fetch(path, status=200, headers=None):
            try:
                answer = self.get(target.https + path, headers)
            except NotYet:
                raise
            except web.NoAnswer as exc:
                wrong.append(f'{path}: {exc}')
                return None
            if answer.status != status:
                wrong.append(f'{path}: HTTP {answer.status}, not {status}')
                return None
            noindex = answer.headers.get('X-Robots-Tag')
            if noindex != ('noindex' if target.preview else None):
                wrong.append(f'{path}: X-Robots-Tag is {noindex!r}')
            return answer

        def ours(path, body):
            if not target.preview and content_type(path) == 'text/html':
                body, script = without_analytics(body)
                if script:
                    scripts.append(script)
            return body == files[path]

        for path in sorted(files):
            ask, status = {'/index.html': ('/', 200), '/404.html': ('/no-such-page', 404)}.get(path, (path, 200))
            answer = fetch(ask, status)
            if not answer:
                continue
            # Cloudflare names the charset for some files and not for others.
            kind = answer.headers.get('Content-Type', '').removesuffix('; charset=utf-8')
            if kind != content_type(path):
                wrong.append(f'{ask}: the content type is {kind!r}, not {content_type(path)!r}')
            # Cloudflare puts its own rules before ours in this zone's robots.txt.
            if path == '/robots.txt' and not target.preview:
                if files[path].strip() not in answer.body:
                    wrong.append("/robots.txt doesn't hold this build's")
            elif not ours(path, answer.body):
                wrong.append(f"{ask} isn't this build's: {len(answer.body)} bytes with sha256 {hashlib.sha256(answer.body).hexdigest()}, "
                             f'not {len(files[path])} with {hashlib.sha256(files[path]).hexdigest()}')
        answer = fetch('/', headers=BROWSER)
        if answer and not ours('/index.html', answer.body):
            wrong.append("a browser gets another page than this build's, beyond Cloudflare's analytics script")
        if target.http:
            try:
                answer = self.get(target.http + '/')
                if answer.status != 301 or answer.headers.get('Location') != target.https + '/':
                    wrong.append(f"http doesn't redirect to {target.https}/: HTTP {answer.status}")
            except web.NoAnswer as exc:
                wrong.append(f'http: {exc}')
        for number in range(1, SAMPLES + 1):
            if wrong:
                break
            answer = fetch('/')
            if answer and not ours('/index.html', answer.body):
                wrong.append(f"request {number} of {SAMPLES} in a row got another page than this build's")
        if wrong:
            raise Wrong('\n'.join(wrong))
        return scripts[-1]
