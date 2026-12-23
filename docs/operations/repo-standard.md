# Managed repository standard

SDLC template version: `2026.11.05.13`.

The template owns the files in `.sdlc/managed.json`; `bin/sdlc check` verifies
their hashes. That includes the `SDLC_VERSION` marker. `apply` takes over an
unmanaged marker only if it is missing or holds the prior manifest version;
reconcile anything else by hand. Repo config (`.sdlc/config.json`), product
instructions, code, tests and deploy commands stay repo-owned. Accounts,
credentials, machine paths and personal setup are never template content.

## Starters

`.sdlc/starters/` holds repo-owned starters for `CLAUDE.md`,
`docs/repository.md`, `REVIEW.md` and `.claude/settings.json`. `apply` adds one
only where nothing exists and never overwrites. They are outside the manifest,
so each repo edits its own. After a cascade, `bin/check-starters --root PATH
--ref origin/main` checks each target keeps their required parts and both
shared `REVIEW.md` sections line for line. Create the `escape` label that
`REVIEW.md` names in each new repository; GitHub doesn't copy labels from a
template.

## Updating and cascading

`bin/sdlc apply --source PATH --target PATH` updates a checkout (`--adopt` the
first time); edited managed files conflict for reconciliation. Maintainers edit
sources, run `bin/sdlc stamp` and tests, and publish a reviewed version.
`bin/sdlc inventory --org ORG` lists active repos.

```sh
bin/sdlc cascade --source /path/to/reviewed-template --workspace /path/to/cascade --org ORGANIZATION --adopt
# Publish prepared changes through contributor PRs and maintainer review.
bin/sdlc cascade --source /path/to/reviewed-template --workspace /path/to/cascade --org ORGANIZATION --verify
```

The source must be a clean reviewed commit. The receipt records the source
identity and every active repo's prepared branch or published head and errors.
Preparation is not completion: `--verify` rereads published files, modes, config
and the inventory; a failure or newly active repo leaves it incomplete. Reuse
the workspace to resume. New repos adopt at creation.

`--verify` first refuses a source whose version differs from the default
branch of the template its `origin` names (a GitHub `https` or `git@` URL).
If a newer version merged during the cascade, cascade that version instead.
It then reads every active repo's published manifest through the GitHub API
and stays incomplete while any is behind, ahead or unreadable.

To see lag at any time:

```sh
bin/sdlc behind --org ORGANIZATION --template OWNER/TEMPLATE   # or --latest VERSION
```

It compares each active repo's `.sdlc/managed.json` version on its default
branch with the template's, as dot-separated integers. Exit 0: all current.
Exit 3: some repo is behind or ahead. Exit 1: the check couldn't finish (the
template, the inventory or a repo's manifest couldn't be read, or versions
have different numbers of parts); that is never "current". Archived repos are
not in the inventory and are skipped. Scheduling the check belongs in the
operator's upkeep, not in repo CI, which would fail on every template release.

## Configuration

Config declares `delivery_profile`, `verification_mode` and `validation`. In the
default `local` mode, independent maintainer receipts with live proof satisfy
the merge gate. `required_checks` applies only in `actions` mode.

Service and artifact repos declare `acceptance_criteria` and `release_criteria`,
described in the repository's deployment doc (`docs/deployment.md`, or the file
`docs/repository.md` names), and may add `acceptance` commands. Scripted
promotion declares `promotion`, `release_verification` and `rollback`; manual
runbooks use `sdlc-release record`. Hooks must verify the artifact they receive,
not just a healthy service. Non-deployable means no release target. A missing
deploy capability is a documented gap, never a placeholder or a relabelling.

A service its host builds from git declares `git_release` (`{"url":
"https://<host>/up"}`) on its default branch; its artifact is then the accepted
commit, verified against the `x-release-commit` header the live `/up` sends
(`docs/operations/sdlc.md`, Acceptance and release).
The declaration sticks: once declared, sha256 artifacts stay refused until the
commit that removes `git_release` adds `git_release_retired` (`{"issue": N}`)
in a reviewed PR.

Artifacts built before configuration use `retained_candidates`
(`docs/operations/local-verification.md`), which pins a reviewed policy
separately from the product bytes; it is no general override.
