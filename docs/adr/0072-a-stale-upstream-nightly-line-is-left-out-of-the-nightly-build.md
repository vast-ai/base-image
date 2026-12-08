# ADR 0072 — A stale upstream nightly line is left out of the nightly build

- **Status:** Proposed
- **Date:** 2026-12-08
- **Decision owner:** base-image maintainers

## Context

`build-vllm.yml` builds a nightly from every line in a fixed list, `nightly` and
`cu129-nightly`. Each line becomes a build cell and a QA cell. The manifest merge for
the run waits on every QA cell, so if one cell is blocked, no cell is published.

Upstream stops publishing a nightly line without deleting its tag. The tag keeps
resolving to the last image it was given. As of 2026-12-08:

| upstream tag | CUDA | image built |
|---|---|---|
| `vllm/vllm-openai:nightly` | 13.2.1 | 2026-12-08 |
| `vllm/vllm-openai:cu135-nightly` | 13.5.0 | 2026-12-08 |
| `vllm/vllm-openai:cu134-nightly` | 13.4.1 | 2026-11-11 |
| `vllm/vllm-openai:cu129-nightly` | 12.9.1 | 2026-10-14 |

The frozen `cu129-nightly` image no longer starts: torchcodec looks for
`libnvrtc.so.13`, which a CUDA 12.9 image does not have. Its QA cell blocks, the
merge is skipped, and `vastai/vllm:nightly-*` has not been published since.
Run 46923184144 on 2026-12-02 is an example. Nothing in this tree changed. The only
way to get a current nightly was to dispatch a single upstream commit as a custom tag.

The list is a claim about which lines upstream publishes. Nothing checks that claim,
and it went stale the way the CUDA labels did in ADR 0035.

## Options considered

**A. Remove `cu129-nightly` from the list.** This is the smallest diff and fixes
today's run. Rejected: it hand-edits a fact about upstream into CI, and the next line
upstream abandons fails the same way. `cu134-nightly` has already been abandoned once.

**B. Let `CUDA_VARIANTS` select nightly lines, as it does release variants.** This is
useful as a manual override. Rejected as the fix: the run still fails by default, and
someone has to notice and dispatch again with the right input.

**C. Read each line's age from its image and leave a stale line out.** The nightly
step already reads each image's config to get the CUDA label (ADR 0035). That config
also records when the image was built (`created`). A line whose image is older than
a threshold is no longer a nightly. It is left out with a workflow warning, and the
lines that are current still build and publish.

**D. Discover lines by listing upstream `*-nightly` tags.** Rejected for now: it
would start building lines nobody has chosen to support. `cu135-nightly` (CUDA 13.5)
would appear the day upstream added it. Which lines to build is our decision. Which of
them are still current is upstream's.

## Decision

Option C, applied to `build-vllm.yml`'s nightly step:

- Each listed line's age is the oldest `created` time across the platforms in its
  index. A line is stale when its age is more than `NIGHTLY_MAX_AGE_DAYS`, which is 7.
  Upstream publishes daily, so 7 days allows for a few missed builds or a holiday
  without dropping a line that is still in use.
- A stale line is left out with a `::warning::` that names it and gives its build
  date.
- The run fails if an image's `created` time cannot be read. This includes one
  platform in an index having no `created`: the other platforms do not vouch for its
  age. This follows ADR 0035: fail rather than guess.
- The run fails if every line is stale, because there is nothing current to build.
- The list of lines is unchanged.

## Binding conditions

- Lint rule L135 requires a nightly step that loops over more than one upstream tag to
  read `created`. The check is per step, as L087's is.
- The age comes from the image config that the CUDA label is read from. It does not
  come from registry metadata such as Docker Hub's `last_updated`, which changes when
  a tag is re-pushed.

## Consequences

- A plain `VLLM_VERSION=nightly` dispatch publishes again: `nightly` builds, and
  `cu129-nightly` is reported and left out.
- If upstream starts publishing `cu129-nightly` again, it returns to the build with no
  change here.
- A nightly can publish with fewer CUDA variants than the list names. The warning on
  the run is where this shows.
- The vllm-omni and sglang nightly steps each build a single upstream tag and are not
  changed. If that tag goes stale, they still build it under today's date.

## What would reverse this

- Upstream publishes nightly lines on a schedule longer than 7 days. The threshold
  would then drop lines that are still current. Raise `NIGHTLY_MAX_AGE_DAYS`.
- We want every line upstream publishes, not a chosen list. That is Option D, and it
  needs a separate decision about which CUDA versions we support.
