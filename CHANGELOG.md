# Changelog

## Unreleased

### Added

- Repository contribution, versioning, agent-scope and measurement rules.
- Detailed modernization roadmap and machine-readable dependency backlog.
- Project-scoped skills for measurement development, release work and Paperclip.
- Dedicated Paperclip project/agent registration and verification documentation.
- Standing project-local Git delivery authorization and a scoped Paperclip Codex permission profile.

### Changed

- All assigned project tasks implement and commit directly on local main with
  one active writer; this replaces the earlier focused-branch workflow.

### Fixed

- Proxy URL normalization is idempotent, preserves decoded percent-encoded
  credentials and validates schemes, gateway hosts, ports and credentials.
- Structured parser results distinguish ignored lines from invalid input and
  retain line numbers, explicit protocol/DNS intent and duplicate origins.
  Duplicate inputs remain in order. Invalid input now raises a credential-safe
  parse error through the compatibility loader; migration notes are in README.
- Parser regression fixtures use synthetic credentials and documentation hosts
  and addresses.

Application version remains 0.1.0 pending the parsing/CLI correctness release
boundary. No release or historical release dates have been invented.
