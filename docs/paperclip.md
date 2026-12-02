# Paperclip operations

The dedicated local company/project/agent is recorded in
`../.agents/paperclip/connection.json`. Only these non-secret IDs belong in Git.
The instance is local at http://127.0.0.1:3100; do not expose its control plane.
The project is private and the repository checkout is its primary local workspace.

The agent uses the installed Codex CLI, an isolated ignored CODEX_HOME under
`.local/paperclip/codex`, existing native host authentication and a separate
Codebase Memory cache/runtime scoped to this exact checkout. No credential bytes
are committed. The local auth link can be removed to disconnect this profile;
revoking host authentication affects other clients using that login.

Timer heartbeats are disabled, on-demand wake is enabled and concurrent runs are
limited to one. Agent creation/skill creation flags are configured false.
This instance can retain wider effective RBAC grants despite those flags; see
`integration-verification.md`. Do not treat flags alone as demonstrated denial.
Project instructions prohibit unassigned delegation and privilege expansion.
No sandbox bypass is enabled. macOS workspace sandboxing is not
a claim of full OS-account isolation; agent instructions and company-scoped API
authorization also enforce project boundaries.

## Local Git delivery

All current and future assigned project tasks implement and commit directly on
local `main`. Verify the active branch before edits/commits, use one writer and
keep focused per-task commits. Do not create task branches/worktrees. The
operator paused the agent and fast-forwarded all feature-branch commits into
main without rewriting their hashes; the old branch is historical. Unexpected
branch changes require stopping writes and reporting the actual checkout state.
This supersedes earlier focused-branch instructions. Remote delivery retains its
separate authorization requirements.

The operator grants standing local Git write authorization for all assigned
aioproxy-check tasks. The adapter selects `--profile aioproxy-project`, layered
from ignored `.local/paperclip/codex/aioproxy-project.config.toml`. The named
permission profile extends `:workspace` and grants this checkout's exact `.git`
directory write access while keeping `.git/config` and `.git/hooks` read-only.
Other protected paths and sandboxing remain in force; existing command-network
behavior is unchanged. Do not enable sandbox bypass for Git delivery.

The private profile must be recreated when provisioning another machine; the
registered relative profile name alone does not install permissions. Its
absolute Git path must match the verified checkout. A linked worktree or another
agent needs an operator-configured profile for its actual Git directory.

Verify with `codex sandbox --profile aioproxy-project --permission-profile
aioproxy-project` from this checkout using the dedicated CODEX_HOME. An owned
synthetic index/object/ref probe passed, preserved HEAD and all pending changes,
and confirmed `.agents` writes were denied. Per-task staging, tests, commits,
CHANGELOG/version rules and evidence remain required. Push, merge, tags and
publication need separate authorization.

## Task scheduling

Assigned backlog is planning inventory. Schedule a bounded ready task by moving
it to todo; actual `blockedByIssueIds` dependencies must be satisfied. Runtime
issue checkout/audit rules come from Paperclip's own injected skill. Read-only
verification must not import the legacy checker while its import side effect
exists. Native MCP and same-daemon CLI are distinct transports and must be
reported accurately.

Source rules/plan/skills are versioned in Git. Local auth, MCP tokens, process
logs, Codex sessions and CBM caches are ignored operational state. Registration
files alone do not provision a fresh machine: install the CLI/MCP binary,
configure local authentication/trust and recreate the per-agent environment.
See `integration-verification.md` for actual observed checks and the saved issue
mapping. Do not treat proposed task acceptance criteria as completed checks.
