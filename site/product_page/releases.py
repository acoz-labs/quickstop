"""Compares releases.json with the releases published on GitHub, which are for plugins only."""
from datetime import datetime, timezone
import json
import re

from . import Problem, web

GITHUB = 'https://api.github.com'
PER_PAGE, PAGES = 100, 10
TAG = re.compile(r'([a-z0-9]+(?:-[a-z0-9]+)*)-v((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))')


class Mismatch(Problem):
    """releases.json and GitHub disagree, so a release isn't finished."""

    def __init__(self, problems):
        super().__init__("releases.json doesn't match GitHub's published releases:\n- " + '\n- '.join(problems))
        self.problems = problems


def parse_tag(tag):
    """(plugin, version), or None for a tag that isn't a plugin's."""
    match = TAG.fullmatch(tag)
    return match.groups() if match else None


def order(version):
    return tuple(map(int, version.split('.')))


def read_published(api=GITHUB):
    """The (plugin, version) of every published release, read without a credential.

    An answer that can't be fully read is an error: a short list would hide a release.
    """
    published = set()
    for page in range(1, PAGES + 1):
        try:
            answer = web.request('GET', f'{api}/repos/acoz-labs/quickstop/releases?per_page={PER_PAGE}&page={page}',
                                 {'Accept': 'application/vnd.github+json'}, timeout=60)
        except web.NoAnswer as exc:
            raise Problem(f"cannot read GitHub's releases: {exc}") from exc
        if answer.status != 200:
            if answer.headers.get('X-RateLimit-Remaining') == '0':
                reset = answer.headers.get('X-RateLimit-Reset', '')
                when = f'after {datetime.fromtimestamp(int(reset), timezone.utc):%H:%M} UTC' if reset.isdecimal() else 'later'
                raise Problem(f"cannot read GitHub's releases: the hourly limit for reads without a login is used up; run this again {when}")
            raise Problem(f"cannot read GitHub's releases: HTTP {answer.status}")
        try:
            listed = json.loads(answer.body)
            entries = [(entry['tag_name'], entry['draft'], entry['prerelease']) for entry in listed]
            if not isinstance(listed, list) or any(not isinstance(tag, str) or type(draft) is not bool or type(early) is not bool for tag, draft, early in entries):
                raise TypeError
        except (ValueError, KeyError, TypeError) as exc:
            raise Problem("cannot read GitHub's releases: unexpected answer") from exc
        for tag, draft, prerelease in entries:
            if draft or prerelease:
                continue
            if not parse_tag(tag):
                raise Problem(f'GitHub has a published release tagged {tag!r}, which isn\'t PLUGIN-vX.Y.Z. It could hide a plugin release, so nothing '
                              'can be checked while it is there. GitHub releases in this repository are for plugins only (docs/delivery.md)')
            published.add(parse_tag(tag))
        if len(listed) < PER_PAGE:
            return published
    raise Problem(f"cannot read GitHub's releases: more than {PER_PAGE * PAGES}")


def compare(advertised, published, not_advertised=()):
    """Raise unless every advertised version is published, and nothing higher is, apart from the tags in not_advertised."""
    def missing(plugin, version):
        return plugin not in advertised or order(version) > order(advertised[plugin])

    for tag in not_advertised:
        release = parse_tag(tag)
        if release not in published:
            raise Problem(f"--not-advertised {tag}: GitHub has no such published release")
        if not missing(*release):
            raise Problem(f'--not-advertised {tag}: releases.json has {release[0]} {advertised[release[0]]}, so this release needs no exception')
    problems = [f"{plugin} {version} is in releases.json, but GitHub has no published release {plugin}-v{version}"
                for plugin, version in sorted(advertised.items()) if (plugin, version) not in published]
    for plugin, version in sorted(published, key=lambda release: (release[0], order(release[1]))):
        if missing(plugin, version) and f'{plugin}-v{version}' not in not_advertised:
            has = f'has {advertised[plugin]}' if plugin in advertised else "doesn't have this plugin"
            problems.append(f"{plugin} {version} is published on GitHub, but releases.json {has}: its pointer PR probably hasn't merged")
    if problems:
        raise Mismatch(problems)
