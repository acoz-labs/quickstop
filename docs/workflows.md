# Workflows in Quickstop

A workflow is a practical guide that a person and their agent can adapt to a
project. It describes decisions, responsibilities, useful artifacts and evidence
of completion. Plugins extend a harness; workflows help people choose and establish
working practices. Keep those expectations separate in listings and instructions.

## Authoring

Put each workflow in `workflows/<name>/` with a readable `README.md` entry point.
Link it from `workflows/README.md` and the repository's introduction. Use ordinary
Markdown and relative links, with supporting files only when they make the guide
easier to use. There is no required file count, native package manifest, installer
or workflow runtime.

Explain the problem, audience, circumstances where the guide helps, and when
adoption would add needless process. Include an agent-facing starting prompt,
then enough concrete guidance for the agent to inspect the existing environment,
identify gaps and make the smallest authorized adaptation. Preserve user boundaries
and applicable repository rules. Document actual limitations rather than claiming
a guide can enforce independent review, permissions or a successful release.

Put the recommended starter prompt in the entry README's first fenced `text`
block. This gives readers a copy control on GitHub. Keep alternatives later in the
guide, with their scope explained.

Use wholly fictional examples. Never copy private project histories, personal
experiences, credentials, machine conventions or inaccessible private references
into public material. Keep process instructions in plain language; a memorable
name does not require metaphors for every step.

## Review and publication

Guidance that changes agent authority or working policy gets independent review
under the code lane, even when its implementation is Markdown. Ordinary editorial
corrections follow the documentation lane. Review the full entry-to-adoption path,
relative links, privacy boundary and adaptation to different project constraints.
Exercise representative examples and distinguish a document walkthrough from a
real agent execution or native harness test.

Workflow publication is a reviewed repository change, verified at its merged
revision. It is not a plugin artifact release and must not alter native indexes,
plugin bytes or version numbers merely to advertise a guide. A stable `main` link
is convenient for discovery; cite a full commit when an adoption decision needs
a reproducible reference. Updating the guide does not silently update consumers'
local adaptations. Correct a published guide through a reviewed change or revert;
retain the earlier revision for provenance.

## The Quickstop page

[The Quickstop page](https://quickstop.acoz.dev) lists plugins only, so publishing or changing a
workflow needs no page publish.

## Shipshape (retired)

Shipshape was retired on 2026-11-05 and superseded by
[software delivery](operations/sdlc.md). Its guide stays in `workflows/shipshape/`
for reference only, because published posts link there, and is no longer updated
when delivery practices change. See its
[retirement note](../workflows/shipshape/README.md).
