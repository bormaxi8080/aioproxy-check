# aioproxy-check project instructions

These rules apply to this repository only. Read `CONTRIBUTING.md`,
`VERSIONING.md` and the relevant sections of `docs/implementation-plan.md`.
`docs/backlog.json` is the canonical task specification; Paperclip mirrors its
task keys and dependency graph.

## Working language for all agents

Every agent, regardless of role, must use the project language explicitly set
during Paperclip installation or deployment. If no language was specified,
use English (EN). For example, a project deployed with Russian (RU) uses Russian.

Use that language for all work, including operational documentation, code
comments, task descriptions, status updates, handoffs, reports, replies,
Git commit subjects and bodies, and GitHub issues, pull requests and reviews.
The language of an incoming message does not override the project language.
Preserve exact identifiers, commands and machine-readable formats, including
`QA PASS` and `REVIEW PASS`. Leave existing language settings unchanged.

## OSINTech identity at Paperclip project creation

When creating a Paperclip project, check the owner's instructions for an
explicit choice about the visual identity from [osintech-brand](https://github.com/bormaxi8080/osintech-brand).

- **Yes** — use the OSINTech identity according to the repository's
  [brand guidelines](https://github.com/bormaxi8080/osintech-brand/blob/main/BRAND-USAGE.md).
  Use only assets approved for the intended context. Follow the repository's
  approval process for changes and publication.
- **No** — do not apply the OSINTech identity. Do not ask again.
- **Unspecified or unclear** — ask the owner during setup, in the project
  language, “Should this project use the OSINTech visual identity from
  osintech-brand? (Yes/No)” Leave the choice pending until the owner answers.
  Do not add brand assets or assume consent while waiting.

Record the explicit answer in the Paperclip project description so all agents
can follow it. Reuse that choice unless the owner changes it. This setup rule
does not change existing projects retroactively.

## Scope and authorization

- Preserve user changes. Inspect status/diff before edits and stage only the
  files belonging to the assigned task. The operator has authorized implementation
  of scheduled project tasks; unscheduled backlog remains planning inventory.
- Work only on the active issue's deliverable. Assigned `backlog` issues are
  planning inventory; do not implement them or promote them to `todo` yourself.
  A ready implementation issue is `todo`/`in_progress` with prerequisites met.
- Live proxy/provider/domain/geo probes need authorization in the task or
  existing session, with target pool and request/time budget. Reuse existing
  authorization; do not ask again for a permission already granted.
- No implicit push, merge, release publication, deployment, credential rotation,
  active provider rotation call, destructive cleanup or history rewriting.
  Execute such actions only when included in the current authorization.
- Never put credentials, tokens, real account data or secret-bearing proxy/source
  URLs in Git, issue text, logs, fixtures or normal artifacts. Use synthetic
  documentation addresses in tests. Credential-bearing exports are explicit.
- Do not read or mutate sibling project runtime, profiles, queues or graphs.
  Oriol can supply an input path; the checker must not import its runtime.

## Project-local Git authorization

The operator authorizes local Git writes for this project and all its current
and future assigned tasks: implement and commit directly on local `main`,
using explicit-path staging after review and required checks. This is standing
authorization; do not ask again or wait for a human-provided commit hash.
Preserve existing changes, use one active writer and follow CONTRIBUTING.md.
Verify the active branch is `main` before edits and commits. Do not create task
branches/worktrees or return to the historical feature branch. If another branch
is unexpectedly active, stop writes and report it rather than switching or
discarding changes. This rule supersedes earlier focused-branch guidance.

On euvds use docs/paperclip.md and the injected execution workspace.
The local Mac Git profile does not provision the server. Protected main
requires a PR, independent approval and CI. Do not bypass those controls.

## Discovery and checks

Use Codebase Memory first for structural discovery when available. Select the
project whose `root_path` exactly matches this checkout; inspect `index_status`,
search symbols, trace relevant relationships and verify cited-path coverage.
Refresh a stale index. Use native search for literals/configuration or a graph
gap, and report fallback honestly. Native grep is not a successful MCP test.
Ignored proxy data, credentials, caches and environments must stay unindexed.

Prefix shell commands with `rtk`; use `rtk proxy <command>` when needed.
Run targeted offline checks; use `PYTHONDONTWRITEBYTECODE=1` for read-only tests.
On euvds use sh scripts/paperclip.sh smoke or test after setup.
For local checks use the locked environment and scripts/offline_suite.py.

## Measurement contracts

- Distinguish gateway address, observed egress IP and declared provider inventory.
- Distinguish logical probes, actual attempts/retries and unique IP assignments.
- Fresh connections do not establish independent assignments under time rotation.
- Exact CIDRs must expand to exactly the observed set. Covering /24s, ASN ranges
  and no-growth sampling do not prove full pool membership or completeness.
- Not observed again does not mean removed. Preserve UTC timestamps, settings,
  source fingerprints, transport identity and unknown historical metadata.
- Keep TLS verification and explicit proxy routing. No silent direct fallback.

## Completion

Follow version/changelog and Git rules. Report changed files, meaningful checks,
limits, remaining work and any commit/PR identifiers. Never claim a tool, agent,
graph check or network probe succeeded without observing its result.

Repo skills are under `.agents/skills/`. Load the relevant skill for release
work, discovery/analysis changes or Paperclip execution; do not load all skills
for unrelated tasks. Bootstrap planning does not require a runtime version bump.
