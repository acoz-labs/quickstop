# Software delivery

Standard version: `2026.11.05.12`.

Issues, the Project board and in-repo docs coordinate work; chat and local notes
do not replace them.

## Authority and roles

The product owner sets outcomes and constraints. Once work is assigned,
maintainer and contributor agents own its delivery: implementation, independent
review, acceptance, merge, release verification and receipts, and Project Status
moves backed by evidence. An explicit stopping point, such as planning-only,
still holds.

Agents settle design, review findings, failed-then-fixed acceptance, flakes,
review-bot noise and happy-path releases against the spec. Never weaken criteria
or fabricate evidence. Escalate to the owner only for:

- a product preference no experiment or constraint settles;
- access, secrets or a capability agents cannot get;
- money or billing;
- irreversible or high-blast operations: force-pushing shared history, migrating
  production data, broadening an allowlist or security boundary, deleting
  someone else's work;
- a deadlock that remedies did not break.

Report the blocker, evidence, attempts, options and a recommendation; continue
unaffected work.

Maintainers write issues, plans and durable docs. Contributors write code,
tests, scripts and executable config, and author code PRs; docs may ride along
with honest attribution. A different authorized maintainer reviews. Separate
GitHub accounts keep authorship and receipts apart.

## Documentation

Write, run the applicable link, format and build checks, publish. No issue,
plan, acceptance or release is needed, nor a PR unless branch protection
requires one. Label proposed behaviour as proposed. Automation-run examples,
workflows, agent authority, policy and config are not prose: they take code
review, as do mixed code and docs. Shared policy changes in the template.

## Plans

Plan before code for a new feature or user-visible behaviour; a security,
authentication or permission change; a release, storage or data-format change;
a paid eval or gate; or more than about three non-test source files. Docs-only
changes, single-file fixes, dependency bumps and approved posts need none. The
issue records `plan: required` or `plan: not required`.

The plan, `docs/changes/<issue>-<slug>/plan.md` (copy
`docs/changes/_template/plan.md`), is the PR branch's first commit, alone. An
independent maintainer reviews it before code; that is not a code review round.
Update it in the same commit as any departing change; code review checks the
diff against it. The folder stays after ship.

## Product code

1. The maintainer writes a bounded issue: outcome, acceptance criteria,
   constraints, validation, release, any stopping point, plan or not.
2. The contributor builds in an isolated worktree and tests meaningful
   behaviour.
3. The contributor's PR links the issue, covers behaviour, validation, docs,
   rollout, rollback and departures from the issue or plan, updates durable
   docs, and requests native GitHub review.
4. The maintainer reviews the current head against the spec, runs the required
   commands, and publishes findings and evidence on the PR. Fixes and responses
   land in the same PR with a new request; every new head needs new review.
5. The maintainer merges, accepts and releases. Failed acceptance returns to
   implementation, retest and review, not to the owner.

A finished coding turn starts the handoff, not acceptance. The coordinator
notices handoffs unprompted; a review request starts no agent. Inspect
interrupted work before retrying, and never start a second implementer or lose
the owning task.

Rendered changes need functional, accessibility and visual evidence from the
real experience, scaled to impact (`docs/operations/ui-acceptance.md` where
present).

## Agent verification

The author never verifies their own change. Another authorized maintainer proves
the current head, and at release the exact candidate, against the real artifact,
in a fresh worktree or container. A compile, coverage, green CI, `APPROVE` or
account switch is not proof. Scale proof to blast radius:

- doc or comment typo: read the change, run the format check;
- behaviour change: meaningful tests plus the issue's scenario;
- release, migration, permission change or user-visible flow: exercise the
  retained artifact or deployed candidate live, including reachable failure and
  recovery paths.

Record what ran, what you saw and what was not covered. Installed Cursor pstack
skills may structure the proof but are optional. Stacked-PR hosts and
unattended overnight merges are not defaults. Merge the reviewed head with its
receipt (`docs/operations/local-verification.md`).

## Acceptance and release

The maintainer accepts the exact candidate against the issue criteria,
separately from contributor tests, keeping the commit, artifact identity,
scenarios, results, reviewer and openable evidence. The code author cannot be
the sole acceptor.

- Service: build once from a fixed merged commit, validate that artifact locally
  or in a temporary production-like environment, accept, promote it, verify
  production, record the release. Staging is optional.
- Artifact: validate and nominate without fictional staging, accept, publish,
  verify.
- Non-deployable: a reviewed merge plus its receipt completes delivery.

Maintenance branches: to ship fixes for an older major version, declare its
branch on the default branch, for example `"maintenance_branches": ["2.x"]` in
`.sdlc/config.json`, in a reviewed PR. Only `<major>.x` names are accepted.
The declaration is read only from the default branch, and the release tool
refuses it unless the commit on the default branch's first-parent history that
last changed it came from a reviewed PR whose own diff made the change, and
every merge on that history since then is a reviewed PR's own merge, made
and signed by GitHub. That
check relies on the default branch refusing force-pushes, as its other
protections do. Release with `bin/sdlc-release nominate --branch 2.x`
(the runner-free path only; the Actions release path stays default-branch only),
using the default branch's `bin/sdlc-release` and `bin/sdlc-evidence` with
`--root` at a clean checkout of the maintenance branch. Every code commit on
that branch must come from a reviewed PR into it; prose-only documentation
commits are exempt, as on the default branch. A maintenance release tags its own
candidate commit in its own line (`2.*` or `v2.*`), never another major and
never "latest"; promotion commands get `RELEASE_MAINTENANCE_BRANCH` to tell
them. `finalize` refuses a candidate without an in-line version tag, with an
out-of-line one, or while "latest" is off the default branch: correct the tag
or "latest", then rerun `finalize`. The default branch must not release in
that major once the maintenance branch is declared.

Git-built services: a service its host builds from git (Render, for example)
has no retained image, so its release is recorded by the accepted commit
instead. Declare it on the default branch in a reviewed PR:
`"git_release": {"url": "https://<host>/up"}` in `.sdlc/config.json`, with
exactly that shape (`https`, no port, path `/up`), on a `service` profile. The
declaration is read only from the default branch, with the same review checks
as maintenance branches. Once the key is there, the artifact is the candidate's
full 40-character commit sha and a sha256 artifact is refused; without it, a
commit sha is refused. The release tool reads the declared URL three times, ten
seconds apart, and each answer must be 200 with one `x-release-commit` header
equal to the full sha (not a prefix); start it after the host reports the
deploy live, and rerun it when it fails. The host's deploy id is recorded when
the release supplies one. The route is runner-free only, and can't be combined
with a maintenance branch or a pre-adoption transition.

The declaration sticks. Once any commit reachable from the default branch's
head has declared `git_release`, the release tool refuses sha256 artifacts for
good, whatever the candidate, even after the key is removed. To go back to
sha256 releases, retire the route in a reviewed PR whose one commit both
removes `git_release` and adds `"git_release_retired": {"issue": N}` (the issue
that decided it); a PR that splits the two over commits must be squashed. Leave
the retirement in place; a later declaration needs its own retirement with a new
issue number. The tool reads that history from the clone it runs in (`--root`,
default the current folder), which must be a full, unfiltered clone with the
default branch fetched: a shallow or partial clone, a graft file, or a missing
or altered object refuses. Two ways round it remain, accepted on the free plan:
force-pushing or resetting the default branch to a history that never declared
it, which the main-branch audit refuses where it runs, and making another branch
the default, which nothing flags yet (#55). The Actions release path doesn't
apply this rule (#54); #54 must land before any repository that declares
`git_release` turns on `SDLC_ACTIONS_ENABLED`.

Exercise migrations, config, permissions and integrations in isolation when
relevant, never destructively on production data. Release-bearing PRs say `Refs
#N` and the issue stays open until delivered; `Closes #N` only when merge
finishes the work.

Changed bytes need new acceptance. A missing acceptance capability is work to
do, never invented success. Releases inside an assigned delivery task need no
new owner sign-off; unrelated data migrations are outside it.

## Workspace cleanup

When a PR is merged or closed (or the task ends), remove the task's unneeded
worktrees, review and verification ones included, and temporary resources.
First check PR status, local, untracked and ignored files, unpushed commits, and
use by processes or sessions; a clean `git status` is not enough. Keep
unfinished work, evidence, artifacts and recovery material. Never force past
changes, locks or use. Touch only what the task created.

Remove worktrees with Git; prune only once directories are gone and commits
kept. Delete a local branch only when its commits are merged or kept and no
other task needs it; a closed
PR proves no merge. Report cleanup at closeout, and for anything kept, why, the
owning role and what frees it, with no machine paths in public.

## Project state

`Inbox -> Ready -> In Progress -> Review -> Release -> Done`

The acting maintainer moves Status when the evidence exists. Blocked is a real
dependency; Parked is deliberate deferral. Discovery and design are not states.
Ready needs an executable issue. Failed review or acceptance returns to In
Progress. Migrating old states keeps the next action and evidence.

## Standards maintenance

Record the change once, update and validate the template, cascade to every
active org repository and verify conformity; `bin/sdlc behind` shows any repo
still behind the template. No pilots or waves: it is
incomplete while any active target is unresolved; recheck archive status at the
end. Repo checks still run. Preserve product content and resolve conflicts in
the same task. Change generated distributions at their source. Maintenance never
authorizes an unrelated deployment.

## Enforcement

Run `bin/sdlc check` for conformity and `bin/sdlc review` before a code merge.
Review checks live identity, exact head, reviewer permission and an independent
receipt for every configured command, with environment, outcomes and logs
that publishing has redacted of local paths. Changed config, a stale or failed
latest run, or an edited log fails. Use branch protection where supported;
audits only detect. Record enforcement gaps.

## Historical work

Past approvals, exceptions and releases stay evidence but authorize no new
candidate. This standard supersedes earlier owner gates and self-review for new
work. Plans already in
`docs/plans/` stay. Existing PRs keep real authorship and get independent
review.
