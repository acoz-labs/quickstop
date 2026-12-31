import re
import subprocess
import unittest
import unittest.mock

from product_page_fixture import REPO, Case, SKILL, build
from product_page import ADDRESS, Problem, frontmatter


def text_of(page):
    """The page's words, without markup."""
    page = re.sub(r'<script.*?</script>', '', page, flags=re.DOTALL)
    return ' '.join(build.html.unescape(re.sub(r'<[^>]+>', ' ', page)).split())


class RepositoryPageTests(unittest.TestCase):
    """The real page. Nothing here names a version or the shelf's order: both come from releases.json and the copy."""

    @classmethod
    def setUpClass(cls):
        cls.site = build.build(REPO)
        cls.page = cls.site.files['/index.html'].decode()
        cls.items = build.shelf(REPO)
        cls.releases = build.marketplace.read_json(REPO / 'releases.json')['releases']

    def section(self, name):
        return re.search(rf'<article class="product product-{name}[ "].*?</article>', self.page, re.DOTALL).group()

    def test_one_checkout_always_gives_the_same_bytes(self):
        self.assertEqual(build.build(REPO), self.site)

    def test_versions_commits_and_commands_are_the_releases(self):
        self.assertEqual(self.site.shows, {release['name']: release['manifest']['version'] for release in self.releases})
        for release in self.releases:
            name, version, path = release['name'], release['manifest']['version'], release['target']['path']
            card, retired = self.section(name), 'retired' in release['manifest'].get('keywords', [])
            self.assertIn(f'v{version}<', card)
            self.assertIn(f"/tree/{release['commit']}/{path}\"", card)
            receipt = re.search(rf'<details class="receipt" id="install-{name}".*?</details>', self.page, re.DOTALL)
            self.assertEqual(bool(receipt), not retired)
            self.assertEqual('OUT OF STOCK' in card and 'product-retired' in card and 'Out of stock · v' in card, retired)
            self.assertEqual(f'href="#install-{name}"' in card, not retired)
            if receipt:
                self.assertIn(f'<pre tabindex="0" id="command-{name}">claude plugin marketplace add acoz-labs/quickstop\nclaude plugin install {name}@quickstop</pre>', receipt.group())
                self.assertIn(f"/blob/{release['commit']}/{path}/README.md\"", receipt.group())
                self.assertIn(f'<span>v{version}</span>', receipt.group())

    def test_shelf_order_and_the_one_new_tag(self):
        self.assertEqual([(item['retired'], -item['stock']) for item in self.items], sorted((item['retired'], -item['stock']) for item in self.items))
        self.assertEqual(re.findall(r'<article class="product product-([\w-]+?)(?: product-retired)?"', self.page), [item['name'] for item in self.items])
        self.assertEqual(self.page.count('class="new-tag"'), 1)
        self.assertIn('class="new-tag"', self.section(self.items[0]['name']))
        self.assertEqual(re.findall(r'<details class="receipt" id="install-([\w-]+)" open>', self.page), [self.items[0]['name']])

    def test_addresses_and_anchors(self):
        for wanted in (f'<link rel="canonical" href="{ADDRESS}/">', f'property="og:url" content="{ADDRESS}/"', f'property="og:image" content="{ADDRESS}/quickstop/social.png"',
                       'An independent project <a href="https://acoz.dev">by Acoz Labs</a>.'):
            self.assertIn(wanted, self.page)
        self.assertIn(f'{ADDRESS}/sitemap.xml', self.site.files['/robots.txt'].decode())
        self.assertIn(f'<loc>{ADDRESS}/</loc>', self.site.files['/sitemap.xml'].decode())
        for one in ('main', 'shelf', 'shelf-title', 'checkout-title', 'service-title', 'style-command'):
            self.assertEqual(self.page.count(f' id="{one}"'), 1, one)
        self.assertNotIn('acoz.dev/projects/quickstop', self.page)

    def test_every_local_address_is_a_file_of_the_build(self):
        for path in (path for path in self.site.files if path.endswith(('.html', '.css'))):
            for used in re.findall(r'(?:(?:href|src)="|url\()(/[^")]*)', self.site.files[path].decode()):
                self.assertTrue(used == '/' or used in self.site.files, f'{path} uses {used}')

    def test_wording_the_page_must_not_use(self):
        """Claims and retired products. A skill's own description may use the words."""
        page = re.sub(r'<p data-skill-description>.*?</p>', '', self.page)
        for wrong in (r'workflow', r'shipshape', r'codex', r'starter prompt', r'no installation needed', r'read (&amp;|and) adapt', r'beats a plain prompt',
                      r'cache', 'claude code' + r'[- ]only', 'claude code' + r' plugin marketplace', r'\bPi\b'):
            self.assertIsNone(re.search(wrong, page, 0 if 'Pi' in wrong else re.IGNORECASE), wrong)
        for badge in re.findall(r'class="exclusive">([^<]*)', self.page):
            self.assertRegex(badge, r'^\S.* exclusive$')

    def test_a_skill_shows_only_its_first_sentence(self):
        words = text_of(self.page)
        for item in self.items:
            release = next(one for one in self.releases if one['name'] == item['name'])
            for part, shown in zip(build.read_parts(REPO, release), item.get('parts', [])):
                self.assertIn(' '.join(shown['description'].split()), words)
                rest = part['description'][len(shown['description']):].strip()
                self.assertFalse(rest and rest in words)

    def test_candidate_parts_can_be_read_before_their_release(self):
        """A released description can't be edited, so one the page can't read must fail here first."""
        found = 0
        for plugin in build.marketplace.read_json(REPO / 'catalog.json')['plugins']:
            folder = REPO / plugin['targets']['claude-code']['path']
            for path in folder.rglob('*.md'):
                if any(pattern.fullmatch(path.relative_to(folder).as_posix()) for _, pattern in build.PART_KINDS):
                    frontmatter.read(path.read_text(encoding='utf-8'), path.relative_to(REPO))
                    found += 1
        self.assertGreater(found, 0)


class ConventionTests(Case):
    def build(self):
        return build.build(self.repo.root).files['/index.html'].decode()

    def refuses(self, *words):
        with self.assertRaises(Problem) as raised:
            self.build()
        for word in words:
            self.assertIn(word, str(raised.exception))

    def order(self, page):
        return re.findall(r'<article class="product product-([a-z]+)', page)

    def test_newest_first_and_retired_last(self):
        self.assertEqual(self.order(self.build()), ['alpha', 'beta'])
        self.repo.release('alpha', '1.0.1', keywords=['retired'])
        page = self.build()
        self.assertEqual(self.order(page), ['beta', 'alpha'])
        self.assertIn('Currently stocking 1 plugin.', page)
        self.assertNotIn('install-alpha', page)
        self.assertEqual((page.count('class="new-tag"'), page.count('class="stamp"')), (1, 1))
        self.repo.release('beta', '1.0.1', keywords=['retired'])
        self.assertNotIn('class="new-tag"', self.build())

    def test_a_candidate_never_shows(self):
        self.repo.add('gamma', 3)
        self.repo.manifest('alpha', '9.9.9')
        self.repo.write('plugins/alpha/skills/alpha/SKILL.md', SKILL.format(name='alpha', description='Unreleased words'))
        self.repo.copy['plugins']['alpha']['inside'] = {'intro': 'In.', 'notes': {}, 'proof': 'Proof.'}
        self.repo.save()
        page = self.build()
        self.assertEqual(self.order(page), ['alpha', 'beta'])
        self.assertIn('Does alpha.', page)
        for hidden in ('9.9.9', 'Unreleased', 'Gamma', 'Use it often'):
            self.assertNotIn(hidden, page)

    def test_the_release_link_follows_the_version(self):
        self.repo.copy['plugins']['alpha']['further_reading'] = [{'release': True}]
        self.repo.release('alpha', '1.2.3')
        self.assertIn('/releases/tag/alpha-v1.2.3">Alpha 1.2.3 release ↗</a>', self.build())

    def test_copy_is_escaped(self):
        self.repo.copy['plugins']['alpha'].update(title='<b>&"', description=['<i>', {'code': '<u>'}], note='$name ${stock}')
        self.repo.save()
        page = self.build()
        self.assertIn('<h3>&lt;b&gt;&amp;&quot;</h3>', page)
        self.assertIn('<p>&lt;i&gt;<code>&lt;u&gt;</code></p>', page)
        self.assertIn('$name ${stock}', page)

    def test_a_new_plugin_needs_copy_and_art(self):
        self.repo.add('gamma', 3, art=False)
        self.repo.release('gamma', '1.0.0')
        self.refuses('gamma', 'site/page/art/gamma.svg')
        self.repo.copy['plugins']['gamma']['package'] = {'mark': 'G', 'caption': 'G'}
        self.repo.save()
        self.refuses('site/page/art/gamma.svg')
        del self.repo.copy['plugins']['gamma']
        self.repo.save()
        self.refuses('gamma 1.0.0', 'no copy')

    def test_art_of_its_own_or_the_package_art_but_not_both(self):
        art, package = self.repo.root / 'site/page/art/alpha.svg', {'mark': 'A', 'caption': 'A'}
        self.repo.copy['plugins']['alpha']['package'] = package
        self.repo.save()
        self.refuses('alpha needs shelf art of its own')
        with unittest.mock.patch.object(build, 'PACKAGED', ('alpha',)):
            self.refuses('alpha keeps its package art')
            art.unlink()
            self.assertEqual(self.order(self.build()), ['alpha', 'beta'])
            del self.repo.copy['plugins']['alpha']['package']
            self.repo.save()
            self.refuses('alpha keeps its package art')

    def test_bad_copy_is_refused(self):
        inside = {'intro': 'In.', 'notes': {}, 'proof': 'Proof.'}
        for change, words in (
                ({'stock': 1}, 'stock number 1'), ({'stock': 0}, 'stock'), ({'stock': '2'}, 'stock'), ({'version': '1.0.0'}, 'version'), ({'retired': True}, 'retired'),
                ({'note': ''}, 'note'), ({'title': 3}, 'title'), ({'description': 'text'}, 'description'), ({'description': [{'bold': 'x'}]}, 'bold'),
                ({'further_reading': [{'label': 'Here', 'href': '/blog/'}]}, 'https://'), ({'further_reading': [{'release': False}]}, 'release'),
                ({'inside': {**inside, 'notes': {'other': {'text': 'x'}}}}, "doesn't ship"), ({'inside': {**inside, 'notes': {'alpha': {'text': 'x', 'typed_only': 'yes'}}}}, 'typed_only'),
                ({'output_style': {'name': 'x'}}, 'note')):
            with self.subTest(change=change):
                self.repo.write('site/storefront.json', {'schema': 1, 'plugins': {**self.repo.copy['plugins'], 'alpha': {**self.repo.copy['plugins']['alpha'], **change}}})
                self.refuses('alpha', words)
        no_stock = {key: value for key, value in self.repo.copy['plugins']['alpha'].items() if key != 'stock'}
        self.repo.write('site/storefront.json', {'schema': 1, 'plugins': {**self.repo.copy['plugins'], 'alpha': no_stock}})
        self.refuses('alpha', 'stock')
        self.repo.write('site/storefront.json', {'schema': 1, 'plugins': {**self.repo.copy['plugins'], 'typo': self.repo.copy['plugins']['alpha']}})
        self.refuses('typo', 'catalog.json')

    def test_ids_in_art_must_be_its_own(self):
        self.repo.write('site/page/art/alpha.svg', '<svg id="shelf"></svg>')
        self.refuses('ids twice: shelf')

    def test_a_link_to_a_missing_id_is_refused(self):
        self.repo.write('site/page/art/alpha.svg', '<svg><a href="#nowhere"></a></svg>')
        self.refuses('missing ids: nowhere')

    def test_a_lock_the_marketplace_check_refuses_builds_nothing(self):
        self.repo.records['alpha']['sha256'] = 'a' * 64
        self.repo.write('releases.json', {'schema': 1, 'releases': list(self.repo.records.values())})
        self.refuses('digest')

    def test_a_shallow_clone_says_so(self):
        subprocess.run(['git', 'clone', '-q', '--depth', '1', f'file://{self.repo.root}', str(self.folder / 'shallow')], check=True, capture_output=True)
        with self.assertRaisesRegex(Problem, 'full history'):
            build.build(self.folder / 'shallow')

    def test_write_refuses_a_folder_that_exists(self):
        site = build.build(self.repo.root)
        build.write(site, self.folder / 'out')
        self.assertEqual((self.folder / 'out/index.html').read_bytes(), site.files['/index.html'])
        with self.assertRaisesRegex(Problem, 'already exists'):
            build.write(site, self.folder / 'out')

    def test_parts_are_read_and_sorted_by_kind(self):
        self.repo.write('plugins/alpha/agents/reader.md', '---\nname: reader\ndescription: Reads. Twice.\ntools:\n  - Read\n---\n')
        self.repo.write('plugins/alpha/output-styles/tidy.md', "---\nname: tidy\ndescription: 'Tidy: it''s neat'\n---\n")
        self.repo.write('plugins/alpha/skills/audit/SKILL.md', '---\nname: audit\ndescription: Audits\ndisable-model-invocation: true\n---\n')
        self.repo.write('plugins/alpha/skills/audit/references/notes.md', 'Not a part')
        self.repo.release('alpha', '1.1.0')
        parts = build.read_parts(self.repo.root, self.repo.records['alpha'])
        self.assertEqual([(part['kind'], part['name'], part['typed_only']) for part in parts],
                         [('output-style', 'tidy', False), ('skill', 'alpha', False), ('skill', 'audit', True), ('agent', 'reader', False)])
        described = build.describe_parts('alpha', {'audit': {'text': 'Typed.', 'typed_only': True}, 'alpha': {'text': 'Not typed.', 'typed_only': True}, 'tidy': {'text': 'Always.'}}, parts)
        self.assertEqual([part['note'] for part in described], ['Always.', None, 'Typed.', None])
        self.assertEqual([part['description'] for part in described], ["Tidy: it's neat", 'Does alpha.', 'Audits', 'Reads. Twice.'])


class FrontmatterTests(unittest.TestCase):
    def read(self, description, more=''):
        return frontmatter.read(f'---\nname: x\ndescription: {description}\n{more}---\nBody\n', 'x.md')

    def test_text_it_reads(self):
        for written, meant in (
                ('Plain text, with commas; and "quotes" inside: ', None), ('Plain, with http://example.com and a#b', 'Plain, with http://example.com and a#b'),
                ('"Quoted: \\"a\\" # b \\u2019"', 'Quoted: "a" # b ’'), ("'It''s: # fine'", "It's: # fine"), ('-dash and 3 ways', '-dash and 3 ways'),
                ('|\n  One\n  two\n\n  three', 'One\ntwo\n\nthree'), ('>-\n  One\n  two\n\n  three', 'One two\nthree')):
            with self.subTest(written=written):
                if meant is None:
                    with self.assertRaises(Problem):
                        self.read(written)
                else:
                    self.assertEqual(self.read(written)[1], meant)
        self.assertEqual(self.read('D', 'disable-model-invocation: true\nallowed-tools:\n- Read\n  - Grep\nother: {a: b}\n'), ('x', 'D', True))
        self.assertFalse(self.read('D', 'disable-model-invocation: false\n')[2])

    def test_text_it_refuses(self):
        for written in ('a: b', 'a:', 'a # b', 'a:\tb', 'a\t# b', '[a, b]', '{a: b}', '*alias', '&anchor a', '!tag a', '@a', '`a`', '- a', '? a', 'null', 'true', '~', '12', '1.5', '"a" b', '"a', "'a", '"\\x41"',
                        'a\n  b', '"a\n  b"', '|\n  a\n    b\n c', '|', '>2\n  a', '%a'):
            with self.subTest(written=written), self.assertRaisesRegex(Problem, r'x\.md'):
                self.read(written)
        for wrong in ('Just text\n', '---\nname: x\n---\n', '---\ndescription: x\n---\n', '---\nname: x\nname: y\ndescription: z\n---\n', '---\nname: x\ndescription: y\nwords\n---\n',
                      '---\nname: x\ndescription: y\ndisable-model-invocation: "true"\n---\n', '---\nname: x\ndescription: y\ndisable-model-invocation: yes\n---\n'):
            with self.subTest(wrong=wrong), self.assertRaises(Problem):
                frontmatter.read(wrong, 'x.md')


class FirstSentenceTests(unittest.TestCase):
    def test_cuts(self):
        for text, first in (
                ('Audit the work, including artifacts, comments, and messages. Run it once.', 'Audit the work, including artifacts, comments, and messages.'),
                ('References (notes, records), questions, and the check. Load one.', 'References (notes, records), questions, and the check.'),
                ('Reads notes (one. Two. Three) first. Then stops.', 'Reads notes (one. Two. Three) first.'),
                ('Reads files, e.g. notes, first. Then stops.', 'Reads files, e.g. notes, first.'),
                ('References, e.g. Markdown notes, for artifacts. Load one.', 'References, e.g. Markdown notes, for artifacts.'),
                ('Ask Dr. Smith first. Then stops.', 'Ask Dr. Smith first.'), ('Reads v1. notes first. Then stops.', 'Reads v1. notes first.'),
                ('Reads it! Then stops.', 'Reads it!'), ('Reads a. Then b) stops.', 'Reads a.'), ('Open (never closed. Then stop.', 'Open (never closed.'),
                ('Open (a. Then (b) stop.', 'Open (a.'), ('Open (a (b) c. Then stop.', 'Open (a (b) c.'), ('Reads cvs. Then stops.', 'Reads cvs.'),
                ('Dr. Smith reads. Then stops.', 'Dr. Smith reads.'), ('E.g. Markdown works. Then stops.', 'E.g. Markdown works.'),
                ('Reads one, i.e. Markdown, first. Then stops.', 'Reads one, i.e. Markdown, first.'), ('I.e. Markdown works. Then stops.', 'I.e. Markdown works.'),
                ('Reads Markdown vs. Text first. Then stops.', 'Reads Markdown vs. Text first.'), ('Reads notes, cf. Chapter two, first. Then stops.', 'Reads notes, cf. Chapter two, first.'),
                ('Ask Mr. Smith first. Then stops.', 'Ask Mr. Smith first.'), ('Ask Mrs. Smith first. Then stops.', 'Ask Mrs. Smith first.'),
                ('Ask Ms. Smith first. Then stops.', 'Ask Ms. Smith first.'), ('🎉🎉🎉 (Uses a. B) stop. Next.', '🎉🎉🎉 (Uses a. B) stop.'),
                ('Open (e.g. Markdown works. Then stop.', 'Open (e.g. Markdown works.'), ('Reads it.  Then stops.', 'Reads it.'), ('Say ‘Stop.’ Then go.', 'Say ‘Stop.’'),
                ('Say "Stop." Then go.', 'Say "Stop."'), ('Say “Stop.” Then go.', 'Say “Stop.”'), ("Say 'Stop!' Then go.", "Say 'Stop!'"),
                ('Say "Stop." then go. Next.', 'Say "Stop." then go.'), ('Say "Stop."', 'Say "Stop."'), ('Reads CLAUDE.md first. Then stops.', 'Reads CLAUDE.md first.'),
                ('Reads it? Then stops.', 'Reads it?'), ('Reads it.', 'Reads it.'), ('Reads it', 'Reads it')):
            with self.subTest(text=text):
                self.assertEqual(build.first_sentence(text), first)


if __name__ == '__main__':
    unittest.main()
