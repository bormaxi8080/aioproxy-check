# Versioning and releases

`pyproject.toml` `[project].version` is the canonical application version.
The modernization batch coordinates its local version at 0.5.0 in AP-14.
Earlier tasks retained baseline 0.1.0 under Unreleased. Intermediate milestone
versions were never published; the dated changelog records local readiness.
See `docs/release-readiness.md`; no tag or publication is implied.

0.5.1 is a compatible deployment patch. Publish the annotated tag and GitHub
Release only against the reviewed, merged revision after successful CI.
Record the release URL and SHA on AIO-51. Release publication is external to
the source tree. An unchecked AP-21 in the tagged snapshot is intentional.

Use Semantic Versioning. Patch versions fix compatible behavior. Minor versions
add user-visible capabilities; before 1.0, a documented breaking contract change
also requires a minor version and migration notes. After 1.0, incompatible public
CLI/artifact changes require a major version. Documentation-only changes do not
automatically bump the application version.

Planned milestones are targets, not releases already made:

| Target | Scope |
| --- | --- |
| 0.1.1 | Parsing correctness, safe imports/logging and credential-safe diagnostics |
| 0.2.0 | Reusable package, contracts, transport telemetry, sources and run journal |
| 0.3.0 | Repeat/timed discovery, budgets, cancellation and validated resume |
| 0.4.0 | Exact inventories, multi-run comparison and historical importer |
| 0.5.0 | Enrichment/domain diagnostics and release-quality offline acceptance |

For each deliverable decide whether it warrants its own patch/minor release;
do not set every task to its milestone version prematurely. Coordinate a single
version update at the release boundary. Keep dependency lock metadata consistent
when packaging changes require it. Synchronize README version displays and
eventual installed package metadata with the canonical version.

Artifact `schema_version` is a separate contract. Version it when serialized
meaning changes and provide validation/migration; an application version bump
does not silently redefine old records. Historical missing metadata remains
unknown. Provider inventory dates are evidence timestamps, not software versions.

CHANGELOG uses `Unreleased` plus dated `X.Y.Z` release sections, with Added,
Changed, Fixed and Removed categories where applicable. Describe actual behavior
and migrations; do not advertise planned features as delivered. Record the exact
commit and passed checks in release evidence. Creating/pushing `vX.Y.Z` tags,
GitHub releases or packages requires release delivery authorization in the task.
The version rules themselves do not grant publication authority.
