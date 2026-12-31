"""Changes one of the page's two Workers through Cloudflare's API, and nothing else in the account."""
import base64
import hashlib
import json
import posixpath
import re
import secrets
from urllib.parse import urlsplit

from . import DOMAIN, Problem, Stopped, web
from .build import content_type, marketplace

API = 'https://api.cloudflare.com/client/v4'
PRODUCTION, PREVIEW = 'quickstop-page', 'quickstop-page-preview'
ZONE = 'acoz.dev'
ACCOUNT = re.compile(r'[0-9a-f]{32}')
OBJECT = re.compile(r'[0-9a-f-]{1,64}')


def check_worker(name, *allowed):
    """With check_domain, the first of two target checks. The second is Cloudflare.check."""
    if not name:
        raise Problem(f"--worker is required: {' or '.join(allowed)}")
    if name not in allowed:
        raise Problem(f"refusing to change the Worker {name!r}: this command changes only {' or '.join(allowed)}")


def check_domain(name):
    if name != DOMAIN:
        raise Problem(f'refusing to change the domain {name!r}: only {DOMAIN}')


class Refused(Problem):
    """Cloudflare's own refusal, with its codes and words and nothing of the request's."""

    def __init__(self, what, status, codes, text):
        super().__init__(f'Cloudflare refused to {what}: HTTP {status}, error codes {codes}: {text}')
        self.status = status


class Cloudflare:
    def __init__(self, account, token, worker, api=API):
        self.account, self.token, self.worker, self.api = account, token, worker, api
        self.uploads = set()  # Upload tokens Cloudflare issued for our Worker.

    # Every request goes through transmit, which checks exactly what it then sends.

    def transmit(self, method, url, headers, body=None):
        self.check(method, url, headers, body)
        return web.request(method, url, headers, body, timeout=120)

    def check(self, method, url, headers, body):
        """Refuse any change that isn't to our own Worker, or to our domain on it, whatever the calling code meant."""
        def refuse(why):
            raise Problem(self.clean(f'refused before sending: {method} {url}: {why}'))

        def sent():
            try:
                value = json.loads(body, object_pairs_hook=marketplace.unique_object)
            except (ValueError, TypeError):
                refuse("the body can't be read")
            return value if isinstance(value, dict) else refuse("the body isn't an object")

        production = self.worker == PRODUCTION
        if self.worker not in (PRODUCTION, PREVIEW):
            refuse("not one of this page's Workers")
        if not ACCOUNT.fullmatch(self.account):
            refuse("the account ID isn't valid")
        start = f'{self.api}/accounts/{self.account}/workers/'
        if not url.startswith(start) or not re.fullmatch(r'[\w.:/?=-]+', url, re.ASCII):
            refuse('not a Workers call on this account')
        path, query = urlsplit(url).path, urlsplit(url).query
        if posixpath.normpath(path) != path:
            refuse('not a plain path')
        call = url[len(start):].split('?')[0]
        if set(headers) - {'Authorization', 'Content-Type'}:
            refuse('unexpected headers')
        bearer = headers.get('Authorization', '').removeprefix('Bearer ')
        if (method, call) == ('POST', 'assets/upload'):
            if bearer not in self.uploads or bearer == self.token:
                refuse('files go only with an upload token issued for this Worker')
            if query != 'base64=true':
                refuse('unexpected options')
            return
        if bearer != self.token:
            refuse('unexpected credential')
        if '?' in url:
            refuse('unexpected options')
        if method == 'GET':
            return
        if (method, call) == ('POST', 'workers'):
            if sent() != {'name': self.worker, 'subdomain': {'enabled': not production, 'previews_enabled': False}}:
                refuse(f'the body must create only {self.worker}, with its public addresses as planned')
        elif method == 'POST' and call in (f'scripts/{self.worker}/assets-upload-session', f'workers/{self.worker}/versions', f'scripts/{self.worker}/deployments'):
            return
        elif (method, call) == ('PUT', 'domains') and production:
            value = sent()
            if not OBJECT.fullmatch(str(value.get('zone_id'))) or value != self.attachment(value['zone_id']):
                refuse(f'the body must attach only {DOMAIN} to {PRODUCTION}')
        elif method == 'DELETE' and call.startswith('domains/') and OBJECT.fullmatch(call.removeprefix('domains/')) and production:
            # The ID says nothing by itself: read what it stands for now.
            held = self.call('read what this ID stands for', 'GET', call)
            if (held.get('id'), held.get('hostname'), held.get('service')) != (call.removeprefix('domains/'), DOMAIN, PRODUCTION):
                refuse(f"this ID isn't {DOMAIN} on {PRODUCTION}")
        else:
            refuse('not a change this program makes')

    def call(self, what, method, call, body=None, kind='application/json', bearer=None):
        """Send one request and return its result."""
        headers = {'Authorization': f'Bearer {self.token if bearer is None else bearer}'}
        if body is not None:
            headers['Content-Type'] = kind
            body = body if isinstance(body, bytes) else json.dumps(body).encode()
        try:
            answer = self.transmit(method, f'{self.api}/accounts/{self.account}/workers/{call}', headers, body)
        except web.NoAnswer as exc:
            raise web.NoAnswer(f'cannot {what}: {exc}') from exc
        try:
            decoded = json.loads(answer.body)
        except ValueError:
            decoded = None
        if not isinstance(decoded, dict):
            decoded = {}
        if answer.status // 100 != 2 or decoded.get('success') is not True:
            errors = [error for error in decoded.get('errors') or [] if isinstance(error, dict)]
            raise Refused(what, answer.status, [error.get('code') for error in errors],
                          self.clean('; '.join(str(error.get('message')) for error in errors)))
        return decoded.get('result') or {}

    def clean(self, text):
        """Keep the credential, the account and any upload token out of a message."""
        for secret in (self.token, self.account, *self.uploads):
            text = text.replace(secret, '[hidden]') if secret else text
        return ''.join(char if char.isprintable() else ' ' for char in text)

    def ensure_worker(self):
        """Create the Worker if it doesn't exist, with its public addresses set from the start; refuse one whose addresses changed."""
        planned = {'enabled': self.worker == PREVIEW, 'previews_enabled': False}
        try:
            found = self.call(f'read the Worker {self.worker}', 'GET', f'workers/{self.worker}')
        except Refused as exc:
            if exc.status != 404:
                raise
            self.call(f'create the Worker {self.worker}', 'POST', 'workers', {'name': self.worker, 'subdomain': planned})
            return
        addresses = found.get('subdomain') or {}
        if found.get('name') != self.worker or {key: addresses.get(key) for key in planned} != planned:
            raise Problem(f"the Worker {self.worker} exists, but its workers.dev or preview address settings aren't the planned ones")

    def upload(self, files, commit):
        """Send the files and create a version, which serves nothing until deploy."""
        manifest, by_hash = {}, {}
        for path, data in files.items():
            # The type is part of the hash, as Cloudflare keeps it with the file.
            key = hashlib.sha256(content_type(path).encode() + b'\n' + data).hexdigest()[:32]
            manifest[path], by_hash[key] = {'hash': key, 'size': len(data)}, path
        session = self.call('start the file upload', 'POST', f'scripts/{self.worker}/assets-upload-session', {'manifest': manifest})
        if not session.get('jwt'):
            raise Problem('cannot upload the files: Cloudflare gave no upload token')
        self.uploads.add(session['jwt'])
        buckets = session.get('buckets') or []
        done = '' if buckets else session['jwt']
        for bucket in buckets:
            boundary, parts = secrets.token_hex(16), []
            for key in bucket:
                if key not in by_hash:
                    raise Problem("cannot upload the files: Cloudflare asked for one that isn't in this build")
                path = by_hash[key]
                parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"; filename="{key}"\r\nContent-Type: {content_type(path)}\r\n\r\n'.encode()
                             + base64.b64encode(files[path]) + b'\r\n')
            answer = self.call('upload the files', 'POST', 'assets/upload?base64=true', b''.join(parts) + f'--{boundary}--\r\n'.encode(),
                               f'multipart/form-data; boundary={boundary}', session['jwt'])
            if answer.get('jwt'):
                self.uploads.add(answer['jwt'])
                done = answer['jwt']
        if not done:
            raise Problem("cannot upload the files: Cloudflare didn't confirm that it has them all")
        config = {'html_handling': 'auto-trailing-slash'}
        if '/404.html' in files:
            config['not_found_handling'] = '404-page'
        version = {'compatibility_date': '2026-12-01', 'assets': {'jwt': done, 'config': config},
                   'annotations': {'workers/tag': commit, 'workers/message': f'Quickstop page from commit {commit}'}}
        if self.worker == PREVIEW:
            rule = base64.b64encode(b'/*\n  X-Robots-Tag: noindex\n').decode()
            version['modules'] = [{'name': '_headers', 'content_type': 'text/plain', 'content_base64': rule}]
        made = self.call('create a version', 'POST', f'workers/{self.worker}/versions', version).get('id')
        if not OBJECT.fullmatch(str(made)):
            raise Problem('cannot create a version: unexpected answer')
        return made

    def active(self):
        """The version that serves every request, or '' before the first deployment."""
        try:
            deployments = self.call('read the active version', 'GET', f'scripts/{self.worker}/deployments').get('deployments')
        except Refused as exc:
            if exc.status != 404:
                raise
            deployments = None
        if not deployments:
            return ''
        versions = deployments[0].get('versions') or []
        if len(versions) != 1 or versions[0].get('percentage') != 100:
            raise Problem('the active deployment is split between versions, which this program never does; settle it in the dashboard first')
        return versions[0]['version_id']

    def commit_of(self, version):
        """The commit a version was built from, as upload recorded it."""
        if not OBJECT.fullmatch(version):
            raise Problem(f"{version!r} isn't a version ID")
        found = self.call(f'read the version {version}', 'GET', f'workers/{self.worker}/versions/{version}')
        return (found.get('annotations') or {}).get('workers/tag', '')

    def deploy(self, version, before, message, note):
        """Send every request to a version, unless another deployment was made since before was read.

        note is told whether the version took over: 'unknown' while the request is out, because an
        answer can be lost, or the run stopped, after Cloudflare acted.
        """
        now = self.active()
        if now != before:
            raise Problem(f'someone else deployed meanwhile: the active version is {now!r}, not {before!r}; nothing was switched')
        note('unknown')
        try:
            self.call('deploy the version', 'POST', f'scripts/{self.worker}/deployments',
                      {'strategy': 'percentage', 'versions': [{'version_id': version, 'percentage': 100}], 'annotations': {'workers/message': message}})
        except Refused as exc:
            if exc.status // 100 == 4:
                note('no')
            else:
                self.settle(version, note)
            raise
        except (Problem, Stopped):
            self.settle(version, note)
            raise
        note('yes')

    def settle(self, version, note):
        """After a lost answer. The old version still being active proves nothing: the request may land yet."""
        try:
            if self.active() == version:
                note('yes')
        except Problem:
            pass

    def domains(self):
        """Our domain's record, and the zone's ID, which the zone API would need another permission for."""
        found = self.call('list the Worker domains', 'GET', 'domains') or []
        zone = next((one.get('zone_id') for one in found if one.get('zone_name') == ZONE), None)
        return next((one for one in found if one.get('hostname') == DOMAIN), None), zone

    @staticmethod
    def attachment(zone):
        return {'hostname': DOMAIN, 'service': PRODUCTION, 'zone_id': zone, 'zone_name': ZONE, 'enabled': True, 'previews_enabled': False}

    def attach(self, zone):
        self.call(f'attach {DOMAIN}', 'PUT', 'domains', self.attachment(zone))

    def detach(self, identifier):
        self.call(f'detach {DOMAIN}', 'DELETE', f'domains/{identifier}')

    def preview_address(self):
        """The preview Worker's workers.dev address."""
        name = self.call('read the workers.dev name', 'GET', 'subdomain').get('subdomain')
        if not re.fullmatch(r'[a-z0-9-]{1,63}', str(name)):
            raise Problem('cannot read the workers.dev name: unexpected answer')
        return f'https://{PREVIEW}.{name}.workers.dev'
