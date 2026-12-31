"""Builds the page from releases.json, the plugin files it pins, and the reviewed copy.

It uses no network, clock or environment, so one commit always gives the same bytes.
"""
from dataclasses import dataclass
import html
from html.parser import HTMLParser
import importlib.machinery
import importlib.util
from pathlib import Path
import re
import string

from . import ADDRESS, REPOSITORY, Problem, frontmatter

# Their shelf art is a drawn package. Every later plugin brings an art file of its own.
PACKAGED = ('writing-for-humans', 'claudit')
CONTENT_TYPES = {'.html': 'text/html', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png',
                 '.woff2': 'font/woff2', '.xml': 'application/xml', '.txt': 'text/plain'}
# In the order the page lists them.
PART_KINDS = (('output-style', re.compile(r'output-styles/[^/]+\.md')), ('skill', re.compile(r'skills/[^/]+/SKILL\.md')),
              ('agent', re.compile(r'agents/[^/]+\.md')))
# A full stop after one of these doesn't end a sentence, whatever follows it.
ABBREVIATION = re.compile(r'(^|[\s(])([Ee]\.g|[Ii]\.e|vs|cf|Dr|Mrs?|Ms)\.$')

loader = importlib.machinery.SourceFileLoader('product_page_marketplace', str(Path(__file__).resolve().parents[2] / 'bin/check-marketplace'))
marketplace = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(marketplace)


@dataclass
class Site:
    files: dict  # Every file's bytes, by its path on the server.
    shows: dict  # The version the page shows, by plugin.


class Html(str):
    """Markup. Any other text is escaped before it goes into a template."""


def fill(template, **values):
    return Html(string.Template(template).substitute(
        {key: value if isinstance(value, Html) else html.escape(str(value)) for key, value in values.items()}))


def content_type(path):
    return CONTENT_TYPES[Path(path).suffix]


def first_sentence(text):
    """The text up to its first sentence end, or all of it if it has none.

    A sentence doesn't end inside parentheses, after a known abbreviation, or before a
    lower-case word. A closing quote after the end mark belongs to the sentence.
    """
    spans, opened = [], []
    for bracket in re.finditer(r'[()]', text):
        if bracket.group() == '(':
            opened.append(bracket.start())
        elif opened:
            spans.append((opened.pop(), bracket.start()))
    for mark in re.finditer(r'[.!?]', text):
        if any(start < mark.start() < end for start, end in spans):
            continue
        end = mark.end() + len(re.match(r'''["'”’]*''', text[mark.end():]).group())
        rest = text[end:]
        if not rest.strip():
            return text[:end]
        if rest[0].isspace() and rest.lstrip()[0].isupper() and not ABBREVIATION.search(text[:mark.end()]):
            return text[:end]
    return text


def read_parts(root, release):
    """What a release ships, from its own commit: main can hold edits that aren't released."""
    commit, prefix = release['commit'], release['target']['path'] + '/'
    paths = [path[len(prefix):] for path in marketplace.git(root, 'ls-tree', '-r', '--name-only', '-z', commit, '--', prefix).split('\0') if path]
    parts = []
    for kind, pattern in PART_KINDS:
        found = [(*frontmatter.read(marketplace.git(root, 'show', f'{commit}:{prefix}{path}'), prefix + path), kind)
                 for path in paths if pattern.fullmatch(path)]
        parts += sorted(found, key=lambda part: (part[0].casefold(), part[0]))
    if not parts:
        raise Problem(f"{release['name']} ships no parts at {commit}")
    return [{'kind': kind, 'name': name, 'description': description, 'typed_only': typed} for name, description, typed, kind in parts]


def describe_parts(plugin, notes, shipped):
    """Join the copy's notes to the shipped parts. A skill's description is written for agents, so only its first sentence shows."""
    unknown = sorted(set(notes) - {part['name'] for part in shipped})
    if unknown:
        raise Problem(f"site/storefront.json, {plugin}: a note for {', '.join(unknown)}, which the release doesn't ship")
    described = []
    for part in shipped:
        note = notes.get(part['name'], {})
        shown = part['typed_only'] or not note.get('typed_only')
        described.append({**part, 'note': note.get('text') if shown else None,
                          'description': first_sentence(part['description']) if part['kind'] == 'skill' else part['description']})
    return described


def fields(value, where, required=(), optional=()):
    if not isinstance(value, dict):
        raise Problem(f'{where} must be an object')
    wrong = sorted(set(required) - set(value)) + sorted(set(value) - set(required) - set(optional))
    if wrong:
        raise Problem(f"{where}: missing or unknown field: {', '.join(wrong)}")


def texts(value, where, *names):
    for name in names:
        if name in value and (not isinstance(value[name], str) or not value[name].strip()):
            raise Problem(f'{where}: {name} must be text')


def listed(value, where):
    if not isinstance(value, list) or not value:
        raise Problem(f'{where} must be a list')
    return value


def read_copy(root):
    """The storefront copy by plugin, with every field checked."""
    copy = marketplace.read_json(root / 'site/storefront.json')
    fields(copy, 'site/storefront.json', ('schema', 'plugins'))
    if copy['schema'] != 1 or not isinstance(copy['plugins'], dict):
        raise Problem('site/storefront.json has an unknown schema')
    known = {plugin['name'] for plugin in marketplace.read_json(root / 'catalog.json')['plugins']}
    stock = {}
    for name, item in copy['plugins'].items():
        where = f'site/storefront.json, {name}'
        if name not in known:
            raise Problem(f"{where}: catalog.json doesn't have this plugin")
        fields(item, where, ('title', 'stock', 'description', 'note'), ('exclusive', 'package', 'output_style', 'inside', 'further_reading'))
        texts(item, where, 'title', 'note', 'exclusive')
        if type(item['stock']) is not int or item['stock'] < 1:
            raise Problem(f'{where}: stock must be a number from 1')
        if item['stock'] in stock:
            raise Problem(f"{where}: stock number {item['stock']} is {stock[item['stock']]}'s; a new plugin takes the next free one")
        stock[item['stock']] = name
        for part in listed(item['description'], f'{where}: description'):
            if isinstance(part, dict):
                fields(part, f'{where}: description', ('code',))
                texts(part, f'{where}: description', 'code')
            elif not isinstance(part, str):
                raise Problem(f'{where}: description must hold text or code')
        if 'package' in item:
            fields(item['package'], f'{where}: package', ('mark', 'caption'))
            texts(item['package'], f'{where}: package', 'mark', 'caption')
        if 'output_style' in item:
            fields(item['output_style'], f'{where}: output_style', ('name', 'note'))
            texts(item['output_style'], f'{where}: output_style', 'name', 'note')
        if 'inside' in item:
            inside = item['inside']
            fields(inside, f'{where}: inside', ('intro', 'notes', 'proof'))
            texts(inside, f'{where}: inside', 'intro', 'proof')
            fields(inside['notes'], f'{where}: notes', optional=inside['notes'])
            for part, note in inside['notes'].items():
                fields(note, f'{where}: note for {part}', ('text',), ('typed_only',))
                texts(note, f'{where}: note for {part}', 'text')
                if type(note.get('typed_only', True)) is not bool:
                    raise Problem(f'{where}: note for {part}: typed_only must be true or false')
        for link in listed(item['further_reading'], f'{where}: further_reading') if 'further_reading' in item else []:
            if link == {'release': True}:
                continue
            fields(link, f'{where}: further_reading', ('label', 'href'))
            texts(link, f'{where}: further_reading', 'label', 'href')
            if not link['href'].startswith('https://'):
                raise Problem(f"{where}: further_reading: {link['href']} must start with https://")
    return copy['plugins']


def shelf(root):
    """Every advertised plugin, as the page shows it: newest first by stock number, retired ones last."""
    copy, items = read_copy(root), []
    for release in marketplace.read_json(root / 'releases.json')['releases']:
        name, version, path = release['name'], release['manifest']['version'], release['target']['path']
        if name not in copy:
            raise Problem(f'{name} {version} is in releases.json but has no copy in site/storefront.json')
        art = root / 'site/page/art' / f'{name}.svg'
        if (name in PACKAGED) != ('package' in copy[name]) or (name in PACKAGED) == art.is_file():
            raise Problem(f"{name} needs shelf art of its own at site/page/art/{name}.svg" if name not in PACKAGED
                          else f'{name} keeps its package art: a package in site/storefront.json, and no art file')
        item = {**copy[name], 'name': name, 'version': version, 'retired': 'retired' in release['manifest'].get('keywords', []),
                'art': None if name in PACKAGED else Html(art.read_text(encoding='utf-8').strip()),
                'source': f"{REPOSITORY}/tree/{release['commit']}/{path}", 'guide': f"{REPOSITORY}/blob/{release['commit']}/{path}/README.md"}
        shipped = read_parts(root, release)
        if 'inside' in item:
            item['parts'] = describe_parts(name, item['inside']['notes'], shipped)
        items.append(item)
    if not items:
        raise Problem('releases.json advertises no plugin')
    return sorted(items, key=lambda item: (item['retired'], -item['stock']))


def markup(items, template):
    return Html(''.join(fill(template, **item) for item in items))


def exclusive(item):
    return fill('<span class="exclusive">${tool} exclusive</span>', tool=item['exclusive']) if 'exclusive' in item else Html()


def card(template, item, first):
    art = Html(f"<div class=\"can\">{item['art']}</div>") if item['art'] else fill(
        '<div class="package"><div class="package-top">QUICKSTOP ESSENTIALS</div> <span class="package-mark">${mark}</span> '
        '<strong>${title}</strong> <span class="package-caption">${caption}</span></div>', title=item['title'], **item['package'])
    inside = reading = Html()
    if 'inside' in item:
        parts = Html(''.join(fill(
            '<li><span class="part-kind">${kind}</span> <strong>${name}</strong> <p${skill}>${description}</p>${note}</li>',
            kind=part['kind'].replace('-', ' '), name=part['name'], description=part['description'],
            skill=Html(' data-skill-description' if part['kind'] == 'skill' else ''),
            note=fill(' <p class="part-note">${note}</p>', note=part['note']) if part['note'] else Html()) for part in item['parts']))
        inside = fill('<div class="product-inside"><h4>What\'s inside</h4> <p>${intro}</p> <ul>${parts}</ul> <p class="product-proof">${proof}</p></div>',
                      intro=item['inside']['intro'], proof=item['inside']['proof'], parts=parts)
    if 'further_reading' in item:
        released = {'label': f"{item['title']} {item['version']} release ↗", 'href': f"{REPOSITORY}/releases/tag/{item['name']}-v{item['version']}"}
        links = markup([released if link == {'release': True} else link for link in item['further_reading']], '<li><a href="${href}">${label}</a></li>')
        reading = fill('<div class="product-reading"><h4>Further reading</h4> <ul>${links}</ul></div>', links=links)
    retired = item['retired']
    return fill(
        template, classes=f"product product-{item['name']}" + (' product-retired' if retired else ''), stock=f"{item['stock']:03}",
        new_tag=Html('<span class="new-tag">NEW</span>') if first and not retired else Html(), art=art, exclusive=exclusive(item),
        status=('Out of stock · ' if retired else '') + f"v{item['version']}", title=item['title'], note=item['note'],
        description=Html(''.join(fill('<code>${code}</code>', **part) if isinstance(part, dict) else html.escape(part) for part in item['description'])),
        inside=inside, reading=reading, source=item['source'],
        install=Html() if retired else fill('<a class="button" href="#install-${name}">Install plugin <span aria-hidden="true">↗</span></a>', name=item['name']),
        stamp=Html('<span class="stamp" aria-hidden="true">OUT OF STOCK</span>') if retired else Html())


def receipt(template, item, first):
    style = Html()
    if 'output_style' in item:
        style = fill(
            '<p>Then select the style inside Claude Code:</p> <pre tabindex="0" id="style-command">/output-style ${name}</pre> '
            '<button hidden type="button" data-copy="style-command">Copy style command</button> '
            '<p class="copy-feedback" role="status" aria-live="polite"></p> <p>${note}</p>', **item['output_style'])
    return fill(template, name=item['name'], title=item['title'], version=item['version'], open=Html(' open' if first else ''),
                exclusive=exclusive(item), output_style=style, guide=item['guide'],
                command=f"claude plugin marketplace add acoz-labs/quickstop\nclaude plugin install {item['name']}@quickstop")


class Ids(HTMLParser):
    """Every id in a page, and every link to one."""

    def __init__(self, text):
        super().__init__()
        self.ids, self.links = [], set()
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if 'id' in attrs:
            self.ids.append(attrs['id'])
        if (attrs.get('href') or '').startswith('#'):
            self.links.add(attrs['href'][1:])


def build(root):
    """Return the whole site made from the checkout at root."""
    root = Path(root).resolve()
    try:
        marketplace.validate(root)
        items = shelf(root)
    except (marketplace.Invalid, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Problem(f'the page cannot be built: {exc}') from exc
    page = root / 'site/page'
    template = {name: (page / f'{name}.html').read_text(encoding='utf-8') for name in ('page', 'card', 'receipt')}
    stocked = [item for item in items if not item['retired']]
    index = fill(
        template['page'], address=ADDRESS, repository=REPOSITORY, title='Quickstop — Useful tools. Open late. | acoz.dev',
        description='A little convenience store for your agents. Browse open-source plugins from Acoz Labs and find something useful for your next session.',
        social_alt='Quickstop. Useful tools. Open late. A little convenience store for your agents, with a red stop sign on a yellow storefront.',
        stocking=f"{len(stocked)} {'plugin' if len(stocked) == 1 else 'plugins'}",
        cards=Html(''.join(card(template['card'], item, item is items[0]) for item in items)),
        receipts=Html(''.join(receipt(template['receipt'], item, item is stocked[0]) for item in stocked)))
    found = Ids(index)
    twice = sorted({one for one in found.ids if found.ids.count(one) > 1})
    if twice:
        raise Problem(f"the page has these ids twice: {', '.join(twice)}. Give the ones in shelf art names of their own")
    if found.links - set(found.ids):
        raise Problem(f"the page links to missing ids: {', '.join(sorted(found.links - set(found.ids)))}")
    files = {'/index.html': index.encode(), '/404.html': (page / '404.html').read_bytes(), '/quickstop.css': (page / 'quickstop.css').read_bytes(),
             '/robots.txt': f'User-agent: *\nAllow: /\n\nSitemap: {ADDRESS}/sitemap.xml\n'.encode(),
             '/sitemap.xml': ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                              f'<url><loc>{ADDRESS}/</loc></url></urlset>\n').encode()}
    for path in sorted((page / 'static').rglob('*')):
        if path.is_file():
            files['/' + path.relative_to(page / 'static').as_posix()] = path.read_bytes()
    for path in files:
        if Path(path).suffix not in CONTENT_TYPES:
            raise Problem(f'{path} has no known content type')
    return Site(files, {item['name']: item['version'] for item in items})


def write(site, folder):
    """Put the build into a new folder."""
    folder = Path(folder)
    try:
        folder.mkdir()
        for path, data in site.files.items():
            to = folder / path[1:]
            to.parent.mkdir(parents=True, exist_ok=True)
            to.write_bytes(data)
    except FileExistsError as exc:
        raise Problem(f'{folder} already exists; name a new folder') from exc
    except OSError as exc:
        raise Problem(f'cannot write {folder}: {exc.strerror}') from exc
