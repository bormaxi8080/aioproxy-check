---
name: aioproxy-release
description: Prepare aioproxy-check commits, application or artifact-schema version changes, CHANGELOG entries, release validation, tags or GitHub delivery.
---

# Release and Git delivery

Read `CONTRIBUTING.md` and `VERSIONING.md`. Inspect status and protect unrelated
changes. Determine whether this is documentation, a compatible fix, a capability
addition or a breaking public contract change. `pyproject.toml` is canonical;
artifact schemas have independent versions and migrations.

Update Unreleased with delivered behavior, run targeted offline checks and
inspect staged paths/diff for credentials and generated data. Keep commits
coherent and reference the assigned Paperclip issue. Capture exact commands,
outcomes and commit identifiers in delivery evidence.

Follow the current task's existing authorization for commit/push/PR/tag/release.
Do not ask again for already granted authority and do not infer publication from
a local change request. Do not rewrite shared history or unrelated user work.
Do not bump application versions merely to record planning-only documentation.
