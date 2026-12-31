# Plan: the Quickstop page lives here, at quickstop.acoz.dev

## Issue

Refs [#226](https://github.com/acoz-labs/quickstop/issues/226). The page now at
<https://acoz.dev/projects/quickstop/> moves into this repository and is served at
<https://quickstop.acoz.dev>, and publishing it becomes the last step of every plugin release.

Nothing goes live from this PR. After merge the reviewer publishes the page and attaches the
address. No plugin changes, so there is no version bump and no plugin release. The redirect and
the old page's removal are [acoz#243](https://github.com/acoz-labs/acoz/issues/243), which waits
until the new page is live and verified.

This repeats [mandalore#527](https://github.com/acoz-labs/mandalore/issues/527), which is live. Its
design and its lessons are reused; this plan spells out what is different here.

### Choices

**Python 3.11.15, standard library only.** That is this repository's one toolchain. Mandalore's Go
program is ported with its tests. There is no Go, npm or Wrangler in `bin/ci`, the build or a publish.

**Cloudflare's upload API, called directly.** The calls are the ones Mandalore proved: create the Worker if
it doesn't exist, upload the missing files, create a version, then deploy it. Making the version and deploying it are
separate so that the check for someone else's deploy sits between them.

**Hosting.** Two Workers with static files and no script: `quickstop-page` for production, with its
`workers.dev` address and preview URLs off, and `quickstop-page-preview`, sent with
`X-Robots-Tag: noindex`. Requests for static files are free. No paid feature is used.

### Where the page's facts come from

| On the page | Source |
| --- | --- |
| Version, commit links, retired or not | `releases.json` (retired is the `retired` keyword in its manifest) |
| "What's inside" names and descriptions | The plugin's files at the commit `releases.json` pins, read from git |
| Title, stock number, description, notes, further reading | `site/storefront.json`, reviewed copy |
| Shelf art | `site/page/art/<plugin>.svg` |

- **No version is typed anywhere else, tests included.** Today's copy types one, in "sotsog 0.1.0 release ↗".
  The copy will ask for "a link to the release", and the build fills in the version. The page reads the same.
- **Candidates never show.** The build reads no manifest from the work tree. A plugin that isn't in
  `releases.json` isn't on the page, even when its copy is already here.
- **The release lock is checked first.** The build runs `bin/check-marketplace`'s own validation, so it can't
  use a lock that check refuses. Both need a full clone, and say so in a shallow one.
- **Changelogs.** Today's page shows none, and this is a move, so none is added. That is how this plan reads
  criterion 2: if the page ever shows one, it must come from this repository.
- **Descriptions without a YAML library.** The build needs three frontmatter fields: `name`, `description` and
  `disable-model-invocation`. A small reader takes plain, quoted and block text on them and refuses anything else, such as ` #` or
  `: ` inside a plain value, naming the file, instead of guessing. A released plugin can't be edited, so `bin/ci` runs the reader on the candidate plugins too: an
  unreadable description fails before its release, not after.

### Page conventions the build enforces

- Stocked items come first, newest first by stock number. A stock number that is missing or used twice fails.
- Only the first stocked card carries the NEW tag.
- Retired items come last, with the large "Out of stock" stamp and no install receipt.
- A plugin in `releases.json` without storefront copy fails, and so does an unknown field in the copy or a note about a
  part the release doesn't ship.
- Writing for Humans and Claudit keep their package art. Any other plugin without its own art file fails.
- An `id` used twice fails, because each art file's markup goes into the page.

`docs/plugin-development.md` tells a plugin author the rest: the art is themed, whimsical and original, and never a
real brand's mascot. New copy and art merge in the pointer PR, which is what makes a release public.

### What changes for a reader

Three visible differences, all already allowed:

1. **Footer.** "An independent project." becomes "An independent project by Acoz Labs.", where "by Acoz Labs"
   links to <https://acoz.dev>.
2. **Share card.** Its last line prints "ACOZ.DEV / OPEN SOURCE". It becomes "QUICKSTOP.ACOZ.DEV / OPEN SOURCE".
3. **404 page.** A plain one in the page's colours: "404", "There's no page here." and a link to the page.

The card and the 404 page are commits of their own, so either can be dropped.

Not visible: the canonical URL, `og:url`, share image, sitemap and `robots.txt` name the new address. Links to `/`,
`/open-source/`, `/whoami/` and the blog posts get `https://acoz.dev` in front. The monospace font keeps all six of its
files and today's rules for when each is used; browsers fetch only what a page needs. The home-screen icon comes along, as phones ask for it unprompted.

Unchanged: the "acoz.dev" brand link, "| acoz.dev" in the title, "Back to open source ↗", and every id: `#main`, `#shelf`,
each `#install-<plugin>` and the rest, with the script that opens the matching receipt.

### The commands

`bin/product-page` is one Python process.

| Command | What it does | Credential |
| --- | --- | --- |
| `build --output DIR` | Writes the page to a new folder, without network | no |
| `verify [--release TAG]` | Checks that the live page is this checkout's and is up to date | no |
| `preview --worker quickstop-page-preview` | Deploys to the preview Worker | yes |
| `publish --worker quickstop-page --commit SHA [--release TAG]` | Deploys to production, then verifies | yes |
| `rollback --worker NAME --version ID` | Puts an earlier version back on either Worker, then checks it | yes |
| `detach-domain --worker quickstop-page --domain quickstop.acoz.dev` | Takes the address down | yes |

Each one that changes Cloudflare writes a receipt to a new file outside the checkout.

**Only our two Workers and our one address can be changed.** The account holds other Workers, acoz.dev's among them, so the
target is checked twice:

1. *When the command starts.* `--worker` has no default. Any name but the ones above is refused, and so is any other domain.
2. *Right before each request is sent*, on its final method, path, headers and body. One function checks and sends, and nothing else
   calls Cloudflare. Anything but a read must match a short list. An attach must name our address and
   `quickstop-page`, and is refused if it asks to take the address from another Worker. Cloudflare detaches by ID, so the ID's
   record is read first and must be our address on `quickstop-page`. Redirects aren't followed.

**`publish` refuses, before it uploads anything, when:**

- the checkout has a changed or untracked file, or an ignored one among the page's own files;
- `--commit` isn't HEAD's full SHA, or HEAD isn't the tip of `main` on GitHub;
- `releases.json` doesn't match GitHub's published releases (next section), or GitHub can't be read;
- a credential variable is missing (it names which);
- the address isn't attached and `--attach-domain quickstop.acoz.dev` wasn't given.

#### Matching GitHub's published releases

A plugin's release is the GitHub release tagged `<plugin>-v<version>`. Drafts and prereleases are left out. `publish` and `verify` compare both
ways, and fail naming each mismatch and the pointer PR as the likely missing step:

- **From `releases.json`:** every version in it must be published.
- **From GitHub's list:** no published release may be higher than the version `releases.json` has for its plugin. If the plugin isn't in
  `releases.json` at all, any published release of it fails. That is a new plugin between its first release and its pointer PR.
- **A published tag the program can't read** as `<plugin>-v<version>` fails too, since it may hide a release. The message names the
  tag, and `docs/delivery.md` says that GitHub releases in this repository are for plugins only.

**`--release TAG` ties a run to the release being finished.** It fails unless `releases.json` has exactly that version and the live page shows it.
`publish` checks the first part before it uploads anything. The release procedure always uses it. It is left out when `publish` is run alone, for example after a change to copy.

**`--not-advertised TAG` lets `publish` or `verify` pass without a named release.** `docs/delivery.md` recovers from a bad release by pointing `releases.json` back
at the version before, and the bad one stays published on GitHub. Without the flag, no page could be published until a higher version came out.

- It can be given more than once, and each release that would fail the match must be named.
- It refuses a tag that isn't published, or isn't higher than the advertised version. A plugin with no version in `releases.json` has nothing to be
  higher than, so any published release of it is accepted: a plugin's first release can be withdrawn too.
- The same tag in both flags is refused, and an unreadable tag can't be accepted this way.

**The result can't be mistaken.** The output and the receipt list each release the page shows. They list each `--not-advertised` release apart, as not shown
and not finished, and the receipt names the `--release` one.

#### What `verify` proves

`publish` ends with the same checks:

1. **The live files are ours,** byte for byte, with two exceptions. `robots.txt` only has to contain ours, because Cloudflare adds its own
   text on this zone. And each HTML answer (the page, the 404 page and every repeat) may hold Cloudflare's analytics script, at most once,
   in its known form and place. Today's page has it too. On the preview, outside the zone, no script is allowed.
2. **It stays so.** Ten good rounds in a row, spanning 90 seconds, each asking for the page 20 more times on new connections. Cloudflare
   can serve the version before for about a minute after a deploy. The wait ends after 5 minutes, or 30 if
   the address gave no answer before the publish, as while its certificate is pending.
3. **It is up to date:** the match with GitHub, above, and the release named with `--release`, if any.
4. **The rest:** status codes, content types, the redirect from `http`, and `noindex` on the preview, with no such header at all in production.

`preview`, and a rollback of the preview Worker, don't read GitHub, so a branch can be previewed.

#### Asking for an address that is new

A computer that asks too early for a name can remember "no such name", here for up to 30 minutes. So before its first request to
the production address, the program asks Cloudflare's public DNS over HTTPS whether the name exists, and waits while it doesn't. If this
computer still says "no such host", the check connects to the address public DNS gave. The certificate must be ours either way.

Every request names this tool in its `User-Agent`, because Cloudflare refuses Python's default one.

#### Reruns, stops and the credential

- **A rerun with nothing new** uploads nothing, verifies, writes a receipt and exits 0. `verify` writes none, so after a publish that deployed and then failed its
  check, the same publish is run again. If `main` has moved, it is run from the new tip with the same `--release`.
- **A run that is stopped,** or loses Cloudflare's answer, reads the active version again. Its receipt says whether the new
  version took over: yes, no or unknown.
- **Nothing outlives it.** The program replaces its own process when it switches to the pinned Python, so no wrapper is left. Its only child
  processes are short `git` and interpreter lookups, which don't get the credential.
- **The credential** is read from `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` only, and goes to `api.cloudflare.com` only. Errors carry
  Cloudflare's code and message, never a header, the token, the account ID or a traceback. Python runs isolated, and reads text as UTF-8, from its
  first line, both before and after the switch to the pinned one, so `PYTHONPATH` can't add code to the process that holds the token.

### The release procedure, before and after

**Before.** The candidate is accepted, its GitHub release is published, the pointer PR merges, the result is verified, and the release is
recorded and finalized. The page is refreshed later, through another repository.

**After.** The same steps, with these changes:

1. The pointer PR also brings any new or changed copy and art. A new plugin can't pass `bin/ci` without them.
2. After it merges, `bin/product-page publish … --release <plugin>-v<version>` runs from main's tip and checks that the live page shows that release.
3. The release is then recorded and finalized. That now needs a `product-page-live` result, so **a release isn't finished until
   the live page shows it**. `docs/delivery.md` accepts a receipt as evidence only if it names this release under `--release` and lists it as shown.

If step 2 fails, the published plugin stands and its release stays open. `publish` can be run again alone at any time, also after a
change to copy only.

**Until the first publish is verified,** `product-page-live` is met on the page at acoz.dev, updated through its own repository. #226 tells
which case applies: open means acoz.dev, closed means this page. The release tool reads the criteria from the
candidate's own commit, so a candidate cut before this PR merges isn't asked for the result.

### First publish

The reviewer does this once, after merge:

1. `publish … --attach-domain quickstop.acoz.dev` creates the Worker with its public addresses off, deploys to it, and attaches the
   address. Cloudflare then makes the DNS record and the certificate.
2. It waits up to 30 minutes for the certificate, then verifies. If it is cut off, the same command goes on from there.
3. The reviewer runs the browser checks on the live address, posts the receipt and closes #226. Only then can acoz#243 start.

Mandalore's first publish did all of this on 2026-12-31 with the same credential. If Cloudflare refuses a step, the command stops there and prints
the error code, and the credential isn't widened.

## Files that change

New:

- `bin/product-page`, and the program in `site/product_page/`.
- `site/storefront.json`, and `site/page/`: templates, stylesheet, art, font with its licence, share card, icons and the 404 page.
- `site/browser/`: the browser checks and the share-card generator. They need Playwright, pinned in a package file of their own.
  `bin/ci` doesn't run them, and they never see a credential.
- `tests/test_product_page*.py`, which `bin/ci` already picks up. It builds the real page and uses no network beyond this computer.
- `docs/product-page.md`: the commands, first publish, failures, rollback and browser checks.

Changed:

- `.sdlc/config.json`: `product-page-live` joins `release_criteria`.
- `docs/delivery.md`: the new last step and criterion. Its closing paragraph on the page stops sending readers to the other repository.
- `docs/plugin-development.md`: the page conventions.
- `docs/repository.md`: the commands, the two variable names (never a value), the layout, and lessons.
- `README.md` and `docs/workflows.md`: the links to the old page. The second also describes the page's refresh in the other repository, which is corrected.
- `.gitignore`: the browser checks' `node_modules`.

Not changed: everything under `plugins/`, `catalog.json`, `releases.json`, the generated indexes, `bin/ci`, the shared template's own files, and dated
records in `docs/changes/`.

## Order of work

1. This plan, alone. Code waits for its review.
2. The build, page and copy, with their tests.
3. The one-time comparison with today's page, from a local server.
4. The GitHub check and the deploy, verify, rollback and detach commands, tested against fake servers.
5. The live comparison, tried on <https://mandalore.acoz.dev> (see Proof).
6. The share card, then the 404 page, a commit each. Then the browser checks.
7. The preview, compared and checked in a browser. There, rehearse a second deploy, a rerun with nothing new, and a rollback.
8. The release procedure and docs, a simplify pass, a self-review with the security pass, and the full `bin/ci`.

The first commits are pushed as soon as step 4 is done, for an early read.

## Risks

- **The port loses or alters something.** The comparison covers every element, attribute, text and pixel, and fails on
  anything not listed above.
- **A command changes another Worker, such as acoz.dev's.** Both target checks must fail for that. Tests break each on its own.
- **The token leaks.** Tests put known fake values in the variables, make each call fail, and search all output and the receipt for them.
- **The page names a version nobody can install, or misses one.** That takes a wrong `releases.json` *and* a wrong match with GitHub.
  Tests plant each on its own.
- **A release published on GitHub but not yet pointed to blocks every page publish** for that short time, another plugin's included.
  It is deliberate, and covers a plugin's first release. The message names the release. If another publish can't wait, `--not-advertised` lets it
  through, and that receipt can't finish the release it left out.
- **GitHub's anonymous limit** is 60 requests an hour. If it is used up, the command stops and prints when to run it again.
- **A plugin release ships while this is under way.** The page picks up the version by itself after a rebase. If the old page's copy changes, the same
  change is made here and the comparison is run again.
- **The old page goes stale** if a plugin ships between the first publish and acoz#243. That is short, and the redirect ends it.
- **Cloudflare changes its script.** The check then fails until the new form is allowed here.

## Proof

**Same page.** A script used once, and kept out of the repository, compares the preview with today's page and fails on any difference not
listed above: every element, attribute and text in order; computed styles; every pixel at 320, 390, 600, 601, 768, 901, 1440 and 1600 pixels
wide, which takes in both sides of the 600 px layout change, apart from the footer; and the share card's pixels, apart from its last line. A copy of the old page is kept with the results.

**The parts match.** The parts read from git are compared once with the acoz repository's `parts.json` for the same commits.

**The live comparison works on a real page in this zone, before go-live.** This repository's comparison code runs against
<https://mandalore.acoz.dev>, with the files built from Mandalore's main. It must pass, and must fail with one byte changed. It only reads public pages.

**In `bin/ci`**, with no version typed in any test:

- the real page: ids and anchors, install commands, versions and links from `releases.json`, shelf order, stamps, no link that starts with
  `/` except to the page's own files, and the wording today's checks forbid;
- each convention above, broken once; the first-sentence rule's existing cases; unreadable frontmatter; a candidate that must not show;
- refused targets for each command, sending nothing that changes anything, and the same targets given straight to the sending function;
- each refusal of `publish`; releases that are missing, draft, prerelease or higher than advertised; a plugin's first release; an unreadable tag;
- `--release` with a version the page shows, an older one, a higher one and an unknown plugin;
- `--not-advertised` for a higher release, a withdrawn first release and two at once; refused for an unpublished tag, one that isn't higher, and the same tag as
  `--release`; and never listing its release as shown;
- a module planted through `PYTHONPATH`, which neither stage of the program may load;
- the analytics script on the page, the 404 page, both and neither, for `verify`, a rerun and a rollback; and refused when it is there twice, changed,
  in another place, on another kind of file, or on the preview;
- old answers after a deploy, a deploy by someone else, a lost answer, a stop at each stage, an address with no DNS or certificate yet, and a rollback.

The checks that matter most are also removed one at a time, and a test must fail for each.

**In a browser** (Chromium only, as today): anchors open their receipts, copy buttons and a refused clipboard, keyboard and focus, no JavaScript,
200% text, no sideways scrolling and the 404 page. Today's stamp test is kept: its place, size and single line at 390, 600, 601, 901, 1200 and 1440 px, in the
page's fonts and again in Arial.

**The reviewer exercises on the real thing:** the preview, a refused publish, then the first publish, a rerun that uploads nothing, and the live
checks. The production Worker, attaching the address and the real read of GitHub's releases are theirs; I test those against fake servers only.

## Rollback

- **A bad page after a later publish.** Check out the commit the earlier version was built from, which the receipt names, and run
  `rollback --worker quickstop-page --version ID`. Exit status 3 means the older page is live and lacks a published release, which is then
  unfinished again.
- **The first publish, with no earlier version.** `detach-domain` removes the address. Reopen #226 if it is closed, because its state says
  which page meets `product-page-live`. The old page is still up at acoz.dev, so readers lose nothing.
- **Once acoz#243 redirects the old address here, undo that redirect first,** before taking this page down, and reopen #226. Otherwise readers are left
  with nothing. This page must never redirect to the old address: browsers remember permanent redirects, and would go round in a loop.
- **The code and docs.** Revert the PR. No plugin, release or stored data is involved. Before the first publish, that
  leaves only the preview Worker, which can be deleted.
