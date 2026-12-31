# Quickstop publication

For installable plugins, Quickstop's delivery profile is **artifact**: consumers install plugin files,
not a hosted service. Repository-only marketplace or SDLC maintenance can complete at reviewed
merge when an issue explicitly preserves plugin payloads. It is not a new Claudit
release and supplies no retrospective runtime acceptance for 3.0.0.

## Candidate and acceptance

For a plugin release, keep the issue open (`Refs #N` on implementation PRs).
From the fixed reviewed merged SHA, retain one source archive with
`git archive --format=tar --output=/private/artifacts/quickstop.tar FULL_SHA`.
A source archive is the actual distributable for the current plugin packages,
which hold only Markdown, JSON and licence files. Future compiled plugins must retain their actual built packages,
not substitute a source archive. Preserve each target package identity and the
exact generated catalog/index revision in the candidate record. Hash it with SHA-256 and record
its commit and target package versions. Store it outside the checkout. Nominate that
exact file and the complete implementation PR set with `bin/sdlc-release` using
the commands in [local verification](operations/local-verification.md).

Independently extract and inspect the retained archive in a temporary directory.
Run repository checks in a clean full-history checkout at the same candidate SHA:
release-lock verification needs the pinned historical Git objects, which a source
archive intentionally does not contain. Compare each extracted package digest with
the candidate checkout and exercise the extracted retained package bytes, not a
freshly rebuilt substitute. For every plugin in the release,
follow its `catalog.json` acceptance procedure in an isolated Claude Code setup.
Catalog/fixture checks cannot substitute for installing and exercising actual
packages. Record the Claude Code version and package digest independently:

- `plugin-installation`: each released plugin installs from the retained bytes
  and discovers its declared components.
- `assigned-plugin-scenarios`: actual issue criteria and target-specific workflows
  from its acceptance document; record synthetic inputs and observed outcomes.
- `consumer-state-boundaries`: compare consumer files and state before and after;
  confirm read-only requests and intended write/network/PR boundaries. Use no
  personal configuration or externally sent test PRs without scoped authorization.

For Claudit, use [its Claude Code procedure](acceptance/claudit.md). For Writing for Humans, use [its conversion and bounded follow-up procedures](acceptance/writing-for-humans.md).
Acceptance and version changes are scoped to the affected plugins; retained
evidence must identify unchanged plugins rather than silently reusing a verdict
for changed bytes. Release reports identify results per plugin even when they
roll up under the shared SDLC criterion identifiers.

Supply the actual observations and openable sanitized evidence for these criteria
and `issue-criteria`; run the independent acceptance receipt and release gate.
A missing host or unavailable scenario is a gap to resolve, not a passing result.

## Publication and verification

Candidate source lives in `catalog.json`; advertised packages are selected by
`releases.json`. Claude Code installs commit-pinned subdirectories. No candidate becomes
advertised merely because its source or manifest is merged.

After exact-candidate acceptance, use the existing SDLC gate through:

```sh
bin/marketplace-release promote --name PLUGIN --harness claude-code \
  --commit ACCEPTED_SHA --issue ISSUE --artifact sha256:ARCHIVE_DIGEST \
  --expected-actor MAINTAINER
```

Repeat for each accepted plugin. This prepares the release lock and generated
indexes; it does not publish them or replace independent review. The command
requires live independently authenticated acceptance for the nominated candidate.
Inspect the package digest, manifest snapshot, source commit and acceptance
receipt in the proposed change. Static lock validation proves consistency, not
that a manually written acceptance claim is true. `bin/check-marketplace` also
refuses a record whose commit, version or package digest any lock reachable from
HEAD gave a different provenance, so a published release can't be re-pointed at
another acceptance. That includes commits on your own branch: reverting a provenance
edit in a later commit leaves the edited lock reachable, so the branch stays
refused; rebase the commit out of the branch instead. It needs a full-history clone without grafts and ignores
replace refs. Every publication-pointer PR,
including manual recovery edits, needs independent review against actual release
evidence. Never introduce another legacy-provenance entry to bypass acceptance.
The pointer PR also carries the plugin's new or changed
[copy and shelf art](plugin-development.md#the-plugins-place-on-the-page); `bin/ci` fails for a
new plugin without them.

The initial Claudit pin preserves its previously advertised 3.0.0 bytes and
availability. It is migration evidence, not retrospective product acceptance.
Candidate code and publication pointers have separate revisions: accept source
artifacts at the candidate SHA, then independently review the pointer change that
advertises those exact bytes. Record both revisions without rebuilding artifacts.

After the gate passes, retain an attempt record
and previous advertised version/source before publishing. Attach the retained
archive and checksum to a versioned GitHub Release at the nominated SHA, using
the maintainer identity. Never rebuild or replace existing published assets.
Publish the independently reviewed lock/index change to advertise only the
accepted version. Verify the remote pointers after merge; generating them locally
is not publication.
Download the asset and install from the published marketplace in an isolated
consumer environment; record:

- `published-byte-identity`: downloaded archive SHA-256 equals the accepted digest
  and the release resolves to the nominated commit.
- `marketplace-installation`: the published marketplace loads the same
  accepted package, installs its intended version and passes relevant
  smoke scenarios.
- `recovery-recorded`: previous source/version and recovery steps are retained and
  verified; an initial release is stated explicitly when no predecessor exists.
- `product-page-live`: <https://quickstop.acoz.dev> shows this release, as below.

### The product page

GitHub releases in this repository are for plugins only, each tagged `PLUGIN-vX.Y.Z`. The page's
commands compare them with `releases.json`, and stop at any other tag.

After the pointer PR merges, publish the page from `main`'s tip with
`bin/product-page publish … --release PLUGIN-vX.Y.Z`
([how](product-page.md#publish)). The evidence for `product-page-live` is that run's receipt:
`state` is `done`, `release` names this release, and `shows` lists its version. A receipt that
names no release, or lists this one as not shown, doesn't count. A release isn't
finished until the live page shows it.

If the publish fails, the published plugin stands and its release stays open. If it deployed and
then failed its check, run the same publish again: it uploads nothing new, verifies, and writes
the receipt. If `main` has moved since, publish from the new tip with the same `--release`.

Until the first publish is verified, `product-page-live` is met on the Quickstop page at acoz.dev, updated
through that site's repository. [#226](https://github.com/acoz-labs/quickstop/issues/226) says which applies: open means
acoz.dev, closed means this page.

### Recording the release

`bin/marketplace-release promote` prepares verified pointers; remote publication
still follows the reviewed runbook above. Once actual publication and verification succeed, use `bin/sdlc-release record` and `finalize`
with the observed release report. Do not invent successful deployment receipts.
After an interruption, inspect existing tags, assets, marketplace references and
attempt records before retrying; never overwrite a different artifact.

## Recovery

Retain old immutable artifacts and source identities. Restore the previously
accepted marketplace reference with a reviewed change; never rewrite a release
or reuse its version for different bytes. Verify a clean install and document
consumer update/reinstall instructions, since cached installations are not changed
by a repository rollback. A fix to published plugin bytes uses a new version and
repeats acceptance. After pointing `releases.json` back at an earlier version, publish the page
again, naming the withdrawn release with `--not-advertised`
([page failures and rollback](product-page.md#when-a-command-fails)). Repository-only regressions use an independently reviewed
revert followed by `bin/ci` and current-head evidence.

## Read-and-adapt workflows

Workflow guides are published as reviewed repository documentation, with the
agent-authority review boundary described in [workflow guidance](workflows.md).
For a workflow-only issue that preserves plugin payloads, publication completes
at reviewed merge plus verification of the public entry page, supporting links
and intended guidance at that exact revision. Record actual adaptation review
evidence and limitations. Do not run plugin installation gates or create a
plugin release/version to publish a guide. Mixed changes still require every
affected plugin's existing artifact procedure. Consumer adaptations are never
modified automatically; corrections use reviewed updates or reverts.
