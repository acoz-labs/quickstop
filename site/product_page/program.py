"""The commands of bin/product-page. docs/product-page.md has the procedure."""
import argparse
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

from . import ADDRESS, DOMAIN, REPOSITORY, Problem, Stopped, build, cloudflare, live, releases, web
from .cloudflare import PREVIEW, PRODUCTION

USAGE = f'''Usage: bin/product-page COMMAND [options]

  build --output DIR
      Write the page to a new folder. No network, no credential.
  verify [--release TAG] [--not-advertised TAG ...]
      Check that {ADDRESS} is this checkout's build
      and matches GitHub's published releases. No credential.

These change Cloudflare. They need CLOUDFLARE_API_TOKEN and
CLOUDFLARE_ACCOUNT_ID in the environment, and write a receipt to a new file:

  preview --worker {PREVIEW} --receipt FILE
  publish --worker {PRODUCTION} --commit SHA --receipt FILE
          [--release TAG] [--not-advertised TAG ...]
          [--attach-domain {DOMAIN}]
  rollback --worker NAME --version ID --receipt FILE
  detach-domain --worker {PRODUCTION} --domain {DOMAIN} --receipt FILE

--release TAG          fail unless the live page shows this release
--not-advertised TAG   pass without this release, which stays unfinished

Exit status: 0 done; 1 refused or failed; 2 wrong usage; 3 rolled back, and a
published release is unfinished again.
'''
ROUND_EVERY = 10
GOOD_ROUNDS = 10  # They span 90 s, longer than old answers were seen after a deployment.
WAIT_LIVE = 5 * 60
WAIT_FIRST = 30 * 60  # While the address has no certificate yet.
SHA = re.compile(r'[0-9a-f]{40}')
# What the page is made of and by. An ignored file here would still be read.
OWN = ('bin', 'site/page', 'site/product_page', 'site/storefront.json')


class Usage(Problem):
    """Wrong usage."""


class Unfinished(Problem):
    """The older page is live and lacks a published release."""


@dataclass
class Receipt:
    """Records one run. It never holds the credential, the account or an upload token."""
    command: str
    worker: str = ''
    commit: str = ''
    domain: str = ''
    release: str = ''
    state: str = 'started'
    error: str = ''
    deployed: str = 'no'  # no, yes or unknown
    version: str = ''
    previous_version: str = ''
    shows: dict = field(default_factory=dict)  # Filled only once the live page was seen to show them.
    not_shown_and_not_finished: list = field(default_factory=list)
    analytics_script: str = ''
    files_sha256: dict = field(default_factory=dict)
    started_at: str = ''
    finished_at: str = ''
    path: Path = None

    def save(self):
        if self.path:
            kept = {key: value for key, value in asdict(self).items() if key != 'path' and value not in ('', [], {})}
            # Written beside it first, so a stop halfway leaves the last whole receipt.
            number, name = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name)
            try:
                with open(number, 'w', encoding='utf-8') as file:
                    file.write(json.dumps(kept, indent=2, ensure_ascii=False) + '\n')
                os.replace(name, self.path)
            except BaseException:
                Path(name).unlink(missing_ok=True)
                raise


def utc():
    return f'{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}'


def go_back(first, receipt, commit):
    """How to undo a deployment. first: no working page came before it. commit: what the version before was built from."""
    if first and receipt.worker == PRODUCTION:
        return f'if the address has never worked, take it down: bin/product-page detach-domain --worker {PRODUCTION} --domain {DOMAIN} --receipt FILE'
    if not receipt.previous_version or commit == receipt.commit:
        return 'see an earlier receipt for a version to go back to'
    return (f'go back, from a checkout of commit {commit}: bin/product-page rollback --worker {receipt.worker} '
            f'--version {receipt.previous_version} --receipt FILE')


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Usage(message)


class Program:
    """Tests replace the attributes: the addresses, the clock and what is read from GitHub's git."""

    def __init__(self, root, credential, say=print):
        self.root, self.credential, self.say = Path(root), credential, say
        self.cloudflare_api, self.github_api = cloudflare.API, releases.GITHUB
        self.production = live.Target(ADDRESS, f'http://{DOMAIN}')
        self.lookup, self.preview_address = web.public_addresses, cloudflare.Cloudflare.preview_address
        self.sleep, self.now = time.sleep, time.monotonic
        self.wait_live, self.wait_first = WAIT_LIVE, WAIT_FIRST

    # Command line and receipt.

    def run(self, argv):
        commands = {'build': ('output',), 'verify': ('release', 'not-advertised'), 'preview': ('worker', 'receipt'),
                    'publish': ('worker', 'receipt', 'commit', 'release', 'not-advertised', 'attach-domain'),
                    'rollback': ('worker', 'receipt', 'version'), 'detach-domain': ('worker', 'receipt', 'domain')}
        if not argv or argv[0] not in commands:
            raise Usage(f'unknown command {argv[0]!r}' if argv else 'name a command')
        command = argv[0]
        parser = Parser(add_help=False, allow_abbrev=False)
        for name in commands[command]:
            parser.add_argument(f'--{name}', **({'action': 'append', 'default': []} if name == 'not-advertised' else {'default': ''}))
        options = parser.parse_args(argv[1:])
        # The target comes first: nothing else is read or sent for a wrong one.
        if command != 'build' and command != 'verify':
            cloudflare.check_worker(options.worker, *{'preview': (PREVIEW,), 'rollback': (PRODUCTION, PREVIEW)}.get(command, (PRODUCTION,)))
        if command == 'detach-domain':
            cloudflare.check_domain(options.domain)
        if command == 'publish' and options.attach_domain:
            cloudflare.check_domain(options.attach_domain)
        # As from an unset shell variable, which would otherwise quietly drop the option.
        if any(not arg or arg.endswith('=') for arg in argv[1:]):
            raise Usage('an option has an empty value')
        for tag in [getattr(options, 'release', ''), *getattr(options, 'not_advertised', [])]:
            if tag and not releases.parse_tag(tag):
                raise Usage(f'{tag!r} is not a release tag, PLUGIN-vX.Y.Z')
        if getattr(options, 'release', '') and options.release in options.not_advertised:
            raise Usage(f'{options.release} cannot be both the release being finished and one that is not advertised')
        receipt = Receipt(command, getattr(options, 'worker', ''), release=getattr(options, 'release', ''), started_at=utc())
        if hasattr(options, 'receipt'):
            if not options.receipt:
                raise Usage('--receipt is required')
            receipt.path = self.new_receipt(options.receipt)
        try:
            getattr(self, command.replace('-', '_'))(options, receipt)
            receipt.state = 'done'
        except BaseException as exc:
            receipt.state = 'release unfinished' if isinstance(exc, Unfinished) else 'failed'
            receipt.error = str(exc) if isinstance(exc, (Problem, Stopped)) else type(exc).__name__
            raise
        finally:
            receipt.finished_at = utc()
            receipt.save()

    def new_receipt(self, name):
        """Make the receipt's file, which must be new and outside the checkout, so it neither hides an earlier one nor dirties the tree."""
        path = Path(name).resolve()
        if path.is_relative_to(self.root.resolve()):
            raise Problem('write the receipt outside the checkout')
        try:
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except OSError as exc:
            raise Problem(f'the receipt must be a new file in a folder that exists: {exc.strerror}') from exc
        return path

    # What is built, and from which commit.

    def git(self, *args):
        result = subprocess.run(['git', '-C', str(self.root), *args], capture_output=True, text=True)
        if result.returncode:
            raise Problem(f'git {args[0]} failed')
        return result.stdout.strip()

    def main_tip(self):
        tip = self.git('ls-remote', f'{REPOSITORY}.git', 'refs/heads/main').split('\t')[0]
        if not SHA.fullmatch(tip):
            raise Problem("cannot read main's tip from GitHub")
        return tip

    def clean_head(self):
        """HEAD, once the checkout holds nothing HEAD doesn't."""
        if self.git('status', '--porcelain', '--untracked-files=all'):
            raise Problem('the checkout has changed or untracked files; use a clean one')
        ignored = self.git('status', '--porcelain', '--ignored', '--untracked-files=all', '--', *OWN)
        if ignored:
            raise Problem(f"these ignored files could change the page; delete them first:\n{ignored}")
        return self.git('rev-parse', 'HEAD')

    def made(self, receipt):
        receipt.commit = self.clean_head()
        site = build.build(self.root)
        receipt.files_sha256 = {path: hashlib.sha256(data).hexdigest() for path, data in sorted(site.files.items())}
        return site

    def connect(self, worker):
        token, account = (self.credential.get(name) for name in ('CLOUDFLARE_API_TOKEN', 'CLOUDFLARE_ACCOUNT_ID'))
        if not token:
            raise Problem("CLOUDFLARE_API_TOKEN isn't set")
        if not account:
            raise Problem("CLOUDFLARE_ACCOUNT_ID isn't set")
        if not cloudflare.ACCOUNT.fullmatch(account):
            raise Problem("CLOUDFLARE_ACCOUNT_ID isn't an account ID")
        return cloudflare.Cloudflare(account, token, worker, self.cloudflare_api)

    # What is live.

    def settle(self, target, site, first=False):
        """Check the address until it is right GOOD_ROUNDS times in a row. With first, wait longer while it gives no answer at all."""
        reader, good, start = live.Live(target, self.lookup), 0, self.now()
        limit = self.wait_first if first else self.wait_live
        while True:
            try:
                script, wrong = reader.check(site.files), None
                good += 1
            except (live.Wrong, live.NotYet) as exc:
                good, wrong = 0, exc
            if good == GOOD_ROUNDS:
                return script
            waited = self.now() - start
            if first and (not wrong or reader.answers()):
                first, limit = False, min(limit, waited + self.wait_live)
            if wrong and waited >= limit:
                text = str(wrong)
                if target.preview:  # The preview's address holds the account's name.
                    text = text.replace(target.https.split('://')[1], 'PREVIEW')
                raise Problem(f"the live page isn't this build after {round(waited)} s:\n{text}")
            self.sleep(ROUND_EVERY)

    def match(self, site, options):
        """Compare the build's releases with GitHub's."""
        releases.compare(site.shows, releases.read_published(self.github_api), options.not_advertised)

    def confirm(self, site, receipt, options, first=False):
        """Check that the live page is this build and up to date, and record what it shows."""
        receipt.domain = DOMAIN
        receipt.analytics_script = self.settle(self.production, site, first)
        self.match(site, options)
        self.shown(site, receipt)
        receipt.not_shown_and_not_finished = sorted(set(options.not_advertised))
        for tag in receipt.not_shown_and_not_finished:
            self.say(f'NOT shown and NOT finished: {tag}')

    def shown(self, site, receipt):
        receipt.shows = site.shows
        self.say(f'{ADDRESS} shows ' + ', '.join(f'{plugin} {version}' for plugin, version in site.shows.items()) + f'. Built from {receipt.commit}.')

    @staticmethod
    def want(site, tag):
        """Refuse a --release the page wouldn't show."""
        if tag:
            plugin, version = releases.parse_tag(tag)
            if site.shows.get(plugin) != version:
                raise Problem(f"--release {tag}: releases.json {'has ' + site.shows[plugin] if plugin in site.shows else 'does not have this plugin'}, "
                              "so the page wouldn't show it. Its pointer PR must merge first")

    # Deployment.

    def switch(self, client, receipt, message, back):
        """Deploy the receipt's version and record whether it took over."""
        def note(deployed):
            receipt.deployed = deployed
            receipt.save()

        try:
            client.deploy(receipt.version, receipt.previous_version, message, note)
        except (Problem, Stopped) as exc:
            if receipt.deployed == 'no':
                raise
            now = 'is deployed, though the run ended there' if receipt.deployed == 'yes' else 'may be deployed, or may still be'
            kind = Stopped if isinstance(exc, Stopped) else Problem
            raise kind(f'version {receipt.version} {now}: {exc}\nRun the same command again to settle it, or {back}') from exc

    def put(self, client, site, receipt, back):
        receipt.version = client.upload(site.files, receipt.commit)
        receipt.save()
        self.switch(client, receipt, f'Quickstop page from {receipt.commit}', back)
        self.say(f"Deployed version {receipt.version} to {client.worker}. The version before it: {receipt.previous_version or 'none'}.")

    def serves(self, target, site):
        """Whether the address already serves this build."""
        try:
            live.Live(target, self.lookup).check(site.files)
        except (live.Wrong, live.NotYet):
            return False
        return True

    # Commands.

    def build(self, options, receipt):
        if not options.output:
            raise Usage('--output is required')
        site = build.build(self.root)
        build.write(site, options.output)
        self.say(f'Built the page: {len(site.files)} files, showing ' + ', '.join(f'{plugin} {version}' for plugin, version in site.shows.items()) + '.')

    def verify(self, options, receipt):
        site = self.made(receipt)
        self.want(site, options.release)
        self.confirm(site, receipt, options)

    def preview(self, options, receipt):
        site = self.made(receipt)
        client = self.connect(PREVIEW)
        client.ensure_worker()
        receipt.previous_version = client.active()
        address = self.preview_address(client)
        target = live.Target(address, preview=True)
        if receipt.previous_version and self.serves(target, site):
            self.say('Nothing to deploy: the preview already serves this build.')
        else:
            before = client.commit_of(receipt.previous_version) if receipt.previous_version else ''
            self.put(client, site, receipt, go_back(False, receipt, before))
        self.settle(target, site)
        self.say(f'{address} serves this build.')

    def publish(self, options, receipt):
        head = self.clean_head()
        if options.commit != head:
            raise Problem(f"--commit must be the full SHA of this checkout's HEAD, {head}")
        tip = self.main_tip()
        if head != tip:
            raise Problem(f"HEAD {head} isn't main's tip on GitHub, {tip}")
        site = self.made(receipt)
        self.want(site, options.release)
        self.match(site, options)
        client = self.connect(PRODUCTION)
        ours, zone = client.domains()
        if ours and ours.get('service') != PRODUCTION:
            raise Problem(f"{DOMAIN} is attached to another Worker, {ours.get('service')!r}")
        if not ours and not options.attach_domain:
            raise Problem(f"{DOMAIN} isn't attached yet; the first publish needs --attach-domain {DOMAIN}")
        if not ours and not zone:
            raise Problem(f"cannot find the {cloudflare.ZONE} zone among the account's Worker domains")
        client.ensure_worker()
        receipt.previous_version = client.active()
        before = client.commit_of(receipt.previous_version) if receipt.previous_version else ''
        if ours and receipt.previous_version and self.serves(self.production, site):
            self.say('Nothing to publish: the live page is already this build.')
            self.confirm(site, receipt, options)
            return
        # A first publish cut off while the certificate was pending: this commit is deployed
        # already, and there is only the address to wait for.
        silent = not ours or not live.Live(self.production, self.lookup).answers()
        pending = bool(ours and before == head and silent)
        back = go_back(not ours or pending, receipt, before)
        if pending:
            receipt.version = receipt.previous_version
            self.say(f'Nothing to upload: version {receipt.version}, from this commit, is deployed already. Waiting for the address to answer.')
        else:
            self.put(client, site, receipt, back)
        if not ours:
            client.attach(zone)
            self.say(f'Attached {DOMAIN}. Waiting up to {self.wait_first // 60} minutes for its certificate.')
            # Asked too soon, public DNS can remember for long that the name doesn't exist.
            self.sleep(60)
        try:
            self.confirm(site, receipt, options, first=silent)
        except Problem as exc:
            raise Problem(f"deployed, but not confirmed, so no release is finished: {exc}\n"
                          f'Run the same publish again to check once more and get a receipt, or {back}') from exc

    def rollback(self, options, receipt):
        if not options.version:
            raise Usage('--version is required')
        site = self.made(receipt)
        client = self.connect(options.worker)
        commit = client.commit_of(options.version)
        receipt.version = options.version
        if commit != receipt.commit:
            raise Problem(f'version {options.version} was built from commit {commit!r}; check that commit out first, so the live page can be compared with it')
        target = self.production
        if options.worker == PREVIEW:
            target = live.Target(self.preview_address(client), preview=True)
        else:
            receipt.domain = DOMAIN
        receipt.previous_version = client.active()
        if receipt.previous_version != options.version:
            self.switch(client, receipt, f'Rollback to {options.version}, built from {commit}', 'see an earlier receipt for the version to return to')
        try:
            receipt.analytics_script = self.settle(target, site)
        except Problem as exc:
            raise Problem(f'version {options.version} is deployed, but not confirmed: {exc}') from exc
        self.say(f'Version {options.version} is live on {options.worker} again.')
        if target.preview:
            return
        self.shown(site, receipt)
        try:
            releases.compare(site.shows, releases.read_published(self.github_api))
        except releases.Mismatch as exc:
            receipt.not_shown_and_not_finished = exc.problems
            raise Unfinished(f'the older page is live, but a published release is unfinished again: {exc}') from exc
        except Problem as exc:
            raise Problem(f"the older page is live, but whether it lacks a published release couldn't be checked: {exc}") from exc

    def detach_domain(self, options, receipt):
        receipt.domain = DOMAIN
        client = self.connect(PRODUCTION)
        ours, _ = client.domains()
        if not ours:
            self.say(f"{DOMAIN} isn't attached to anything.")
            return
        if ours.get('service') != PRODUCTION:
            raise Problem(f"{DOMAIN} is attached to another Worker, {ours.get('service')!r}")
        client.detach(ours['id'])
        if client.domains()[0]:
            raise Problem(f'Cloudflare still lists {DOMAIN} as attached')
        self.say(f'Detached {DOMAIN}. The page is down until it is attached again.')


def stop_once(number, frame):
    """The first signal ends the run; later ones let it finish writing down what happened."""
    for one in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(one, signal.SIG_IGN)
    raise Stopped('stopped by a signal')


def main(root, argv, credential):
    for one in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        if signal.getsignal(one) != signal.SIG_IGN:
            signal.signal(one, stop_once)
    try:
        Program(root, credential, lambda text: print(text, flush=True)).run(argv)
    except Usage as exc:
        print(f'product-page: {exc}\n\n{USAGE}', file=sys.stderr, end='')
        return 2
    except (Problem, Stopped) as exc:
        print(f'product-page: {exc}', file=sys.stderr)
        return 3 if isinstance(exc, Unfinished) else 1
    except Exception as exc:  # A traceback could show a request, and with it the credential.
        at = exc.__traceback__
        while at.tb_next:
            at = at.tb_next
        print(f'product-page: unexpected {type(exc).__name__} at {Path(at.tb_frame.f_code.co_filename).name}:{at.tb_lineno}', file=sys.stderr)
        return 1
    return 0
