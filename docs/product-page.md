# The Quickstop page

<https://quickstop.acoz.dev> is built and published from this repository, as the last step of every plugin release.
This page has the commands, the first publish, what to do when one fails, and how to go back.
How a release uses them is in [Quickstop publication](delivery.md#the-product-page); what to write for a plugin is in
[plugin development](plugin-development.md#the-plugins-place-on-the-page).

## What it is made of

| Part | Comes from |
| --- | --- |
| Versions, commits, links to them, and which plugins are retired | `releases.json` |
| "What's inside" | each plugin's files at the commit `releases.json` pins, read from git |
| Titles, descriptions, notes, further reading and stock numbers | `site/storefront.json` |
| Layout, styles, shelf art, share card, icons, font and 404 page | `site/page/` |

A merged candidate never shows before its pointer PR. The build needs a full-history clone.

## Commands

`bin/product-page` needs only Git and the pinned Python. Run it without arguments for every option.

| Command | What it does |
| --- | --- |
| `build --output DIR` | Writes the page to a new folder. No network. |
| `verify [--release TAG]` | Checks that the live page is this checkout's and is up to date. |
| `preview --worker quickstop-page-preview --receipt FILE` | Deploys any clean commit to the preview, which search engines are told to skip. |
| `publish --worker quickstop-page --commit SHA --receipt FILE [--release TAG]` | Deploys the tip of `main`, then verifies it. |
| `rollback --worker NAME --version ID --receipt FILE` | Puts an earlier version back, then checks it. |
| `detach-domain --worker quickstop-page --domain quickstop.acoz.dev --receipt FILE` | Takes the address down. |

The last four change Cloudflare. They read two variables from the environment:

- `CLOUDFLARE_API_TOKEN`: a token that may edit the account's Workers and attach the address in its zone.
- `CLOUDFLARE_ACCOUNT_ID`: the account that holds the two Workers.

Set both for that one command only, from a secret store. Never put them in a file, a log or a GitHub secret, and don't list processes while the command runs.
`build` and `verify` need neither.

The program can change those two Workers and that one address, and nothing else in the account.

Each receipt is a new file outside the checkout. It says whether the new version took over (`deployed`: yes, no or unknown), the version
before it, and, once the live page was checked, the releases it shows. It holds no credential.

## Publish

From a clean, full-history checkout of `main`'s tip, after the pointer PR merged:

```sh
bin/product-page publish --worker quickstop-page --commit "$(git rev-parse HEAD)" \
  --release PLUGIN-vX.Y.Z --receipt /private/artifacts/product-page.json
```

Leave out `--release` when no release is being finished, for example after a change to copy. Then the receipt can't finish one either.

A pass takes at least 90 seconds: Cloudflare can serve the version before for about a minute, so the check repeats until ten rounds in a row are right.
Running it again with nothing new uploads nothing, verifies, and writes a receipt.

### The first publish

Add `--attach-domain quickstop.acoz.dev`. That creates the DNS record and the certificate, and the command waits up to 30 minutes for them. If it is cut off,
run the same command again. **Don't open or look up the address before the command says it answers:** a computer that asks too early can remember "no such name"
for half an hour. The program asks public DNS first for that reason.

Then run the browser checks on the live address, post the receipt on [#226](https://github.com/acoz-labs/quickstop/issues/226) and close it.

## When a command fails

- **It deployed, and then the check failed.** Run the same `publish` again. It uploads nothing new, verifies, and writes the receipt a release needs; `verify` writes none.
  If `main` has moved since, publish from the new tip with the same `--release`. If the page itself is wrong, go back (below).
- **`deployed` is `unknown`.** Run the same command again to settle it.
- **A release is published on GitHub, and `releases.json` doesn't have it.** Usually its pointer PR hasn't merged. Merge that first.
- **A release was withdrawn:** `releases.json` points at the version before, and the bad one stays published on GitHub. Name it with `--not-advertised TAG`,
  once for each. The receipt lists it as not shown and not finished, so it can't finish that release. This also covers a plugin whose first release was withdrawn.
- **A published release has a tag the program can't read.** The message names it. GitHub releases in this repository are for plugins only, tagged `PLUGIN-vX.Y.Z`.
- **GitHub's limit of 60 anonymous requests an hour is used up.** The message says when to run it again.
- **Cloudflare refuses a step.** The message has its error code. Report the missing permission; don't widen the token.
- **The page differs only by a script.** Cloudflare may have changed its analytics script. The one form allowed is in `site/product_page/live.py`.

## Go back

- **To an earlier version.** Check out the commit that version was built from, which its receipt names, and run `rollback` with its version ID. Exit status 3 means that the
  older page is live and lacks a published release, which is then unfinished again.
- **To undo the first publish,** when no earlier version exists: run `detach-domain`. If #226 is closed, reopen it, because its state says which page meets
  `product-page-live`. The old page at acoz.dev is still up.
- **Once acoz.dev redirects its old page here, undo that redirect first,** then take this page down and reopen #226. Otherwise readers are left with nothing.
  This page must never redirect to the old address: browsers remember permanent redirects, and would go round in a loop.

## Browser checks

Run these after a change to `site/page/`, on a build or on the preview, and once on the live address after the first publish. `bin/ci` doesn't run them. They need Node,
and are the only part that does; they never need a credential.

```sh
npm ci --prefix site/browser
npx --prefix site/browser playwright install chromium
node site/browser/checks.mjs FOLDER_OR_ADDRESS [SCREENSHOT_FOLDER]
```

After an edit to the share card (`site/page/static/quickstop/social.svg`), `node site/browser/card.mjs` renders its PNG.
