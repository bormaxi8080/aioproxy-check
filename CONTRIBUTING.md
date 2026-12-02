# Contributing

Read `AGENTS.md` and `VERSIONING.md`. The implementation roadmap is in
`docs/implementation-plan.md`; task contracts are in `docs/backlog.json`.

## Git and GitHub workflow

Implement and commit directly on local `main` for every assigned project task,
as explicitly directed by the operator. Verify `git branch --show-current` is
`main` before editing and committing. Keep one active writer and focused per-task
commits. Do not create task branches/worktrees or resume the historical feature
branch. If another branch is unexpectedly active, stop writes and report its
state. Do not overwrite, stash, reset or amend user work to obtain a clean tree.
This policy supersedes the earlier focused-branch workflow.

Use Conventional Commit subjects: `fix(parser): ...`, `feat(history): ...`,
`docs(workflow): ...`, `test(analysis): ...`, `ci: ...` or `chore: ...`.
Reference the real Paperclip issue in the body/trailer. Keep each commit coherent
and reviewable; generated outputs and credentials do not belong in commits.
Inspect `git diff --check`, the complete staged diff and targeted tests before
committing. Stage explicit paths, not the whole working directory.

Local commits and remote delivery follow the assigned task's authorization.
A task requesting GitHub delivery can authorize push and a PR; do not introduce
another confirmation after that permission was granted. A request to implement
locally does not itself authorize push, merge, tagging or publication. Never
force-push, rewrite shared history or change repository permissions implicitly.
PR descriptions state the trigger/problem, resulting behavior, validation and
material limits. Use the PR template. Branch protection is an operator setting;
documentation alone does not claim it is configured in GitHub.

## Validation

Use the existing locked Python 3.12+ environment. Do not refresh dependencies as
a side effect of unrelated changes. Baseline tests:

```bash
rtk proxy env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m unittest discover -s tests
```

Tests must be offline by default. Add meaningful boundary/behavior tests for
parser, transport, accounting, journal recovery, scheduling and exact set
operations. Use local stand-ins, synthetic addresses and virtual time. Do not
turn the real proxy pool or temporary historical log paths into a CI dependency.
The legacy test data predates this policy; AP-01 replaces credential-like
fixtures. Do not copy their values into new files, issues or comments.

For runnable changes update the relevant tests and user documentation. Record
user-visible changes under `CHANGELOG.md` Unreleased. Follow `VERSIONING.md`
before delivery. A doc-only bootstrap is not an implementation release.

## Task readiness and definition of done

Paperclip backlog records scope; moving an issue to `todo` schedules it. Check
real `blockedByIssueIds` prerequisites, not only parent nesting or prose.
The owner implements its acceptance criteria, validates them offline, updates
docs/version metadata as applicable and records evidence on its own issue.
No new agent, external integration, live measurement or publication is implied
by decomposition of the roadmap.
