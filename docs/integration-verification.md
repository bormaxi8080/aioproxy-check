# Integration verification — 2026-12-02

Historical Mac record. See [current operations](paperclip.md) for euvds.

## Scope and registration

This records observed setup checks, not delivery of planned checker features.
The independent local company is aioproxy-check (`AIO`), company ID
`12bf2f11-1b08-49a5-ba91-39c024f49884`; private project
`6b8b9f9f-6c65-42c0-9559-d80029d1cc63`; agent aioproxy-codex
`36f57d3b-3af6-48fe-bbf4-4262e08695d4`. Workspace is the aioproxy-check
checkout, isolated from Oriol companies. App version remains 0.1.0.

The adapter is codex_local, explicitly CLI, using installed Codex 0.172.0 and
host model preferences gpt-6.1-sol/high. Native authentication is reused through
an ignored local auth link; no token values are in tracked files. Timer polling
is disabled, on-demand wake is enabled, concurrent runs are one, and dangerous
sandbox bypass is false. This is not complete OS-account isolation on macOS.

## Observed checks

- Global Codebase Memory indexing succeeded for the exact repository root;
  native symbol search, call trace, source snippet and cited-path coverage passed.
  Source files had metadata_match/no_recorded_issue. Ignored environments,
  proxy lists, journals and caches were excluded by design.
- A separate agent CBM cache/daemon was initialized. The actual agent verified
  native MCP, exact root and only its own indexed project. Its observed snapshot
  had 264 nodes/613 edges at 2026-12-02T16:28:07Z. Static trace linked
  run_iteration to check_proxy. Coverage is best effort, not exhaustive proof.
- All three new project skills passed the skill-creator validator.
- Local baseline test run passed: 14 tests. The agent independently repeated
  the same offline command and passed 14 tests. The legacy checker was not
  imported or invoked during read-only verification.
- Private historical copies retain source SHA-256 hashes and 70,012 rows each;
  IP counts 618/599/578, union 639 and common intersection 526 were reproduced.
  The copies are ignored operational evidence, not runtime input or Git fixtures.
- The adapter environment test passed valid cwd, executable CLI, native auth
  presence and an actual hello probe at 2026-12-02T16:27:23Z.
- Real issue [AIO-1](http://127.0.0.1:3100/AIO/issues/AIO-1) completed done.
  Run 497378fb-46ab-448c-9217-6d40259c48c7 succeeded with exit 0, between
  16:29:01Z and 16:32:46Z (21:29–21:32 Asia/Almaty).
- Agent-authored comment 81ea1086-336c-4072-8cda-c0d9a5241bdb records identity,
  instructions/skill discovery, native graph operations, tests and journal checks.
- Own private project GET returned 200. With its injected run credential, the
  expressly bounded foreign-company projects GET returned 403; no foreign data
  or mutations were performed.
- The agent verified unchanged hashes for 30 tracked/nonignored files,
  including all six Python files and existing governance files. It did not
  implement roadmap work, perform live proxy probes, commit or push.
- Fourteen implementation issues AIO-2 through AIO-15 were created in backlog,
  assigned to the dedicated agent. Every initial plan has a saved revision and
  all prerequisite relationships were checked via API. See paperclip-tasks.md.

## Effective-permission limitation

The configured canCreateAgents/canCreateSkills/canAssignTasks flags are false,
while this Paperclip version reports effective canAssignTasks=true through a
simple-default policy and retains broader grants (including skill/configuration
and tool-management capabilities). Configuration flags alone are not a verified
RBAC denial. The smoke task inspected these facts without creating/hiring or
assignment mutations. Company isolation was positively tested through the 403.

An operator attempt to narrow the agent membership grants through the documented
member-permissions route returned 403 (the installed route accepts only human
company members). No grants were changed by that attempt. Upstream Paperclip
permission behavior was not patched or bypassed; sandboxing was not weakened.
Use project instructions, explicit task scope and backlog scheduling as workflow
constraints. Any claim of a hard platform restriction requires a supported
permission change and an independently observed authorization decision.

## Git and remaining delivery scope

The initial provisioning added local governance/integration documents and ignore
rules without altering runtime Python, dependencies or application version.
At that checkpoint the files were uncommitted; no push, PR, tag, GitHub release,
branch-protection change or package publication had been performed.

The user subsequently requested committing all pending project changes. This
follow-up records the reviewed governance/integration files in Git; the exact
commit is available in repository history. The documentation-only change keeps
application version 0.1.0. Remote publication is outside this follow-up.
Implementation remains planned in backlog; no task was silently promoted to todo.
