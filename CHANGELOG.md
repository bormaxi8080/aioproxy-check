# Changelog

## Unreleased

## 0.5.2 — 2026-12-20

### Fixed

- Check peak memory when three domain workers are ready. Slow runner setup
  no longer consumes a five-second timeout. The 10 million pairs and strict
  5,000,000-byte peak limit are unchanged.

### Documentation

- Record the owner’s OSINTech identity choice at Paperclip project creation.
  Ask when no explicit choice is provided.

- All agents use the Paperclip deployment language for work, documentation,
  replies and GitHub contributions. English (EN) is the default.

- AP-23 · Record verified PR #4 completion and the server recovery procedure for AIO-53.

- AP-23 · Separate SSH review receipts and operator acceptance. Record the QA timeout.

- Record the v0.5.1 publication in AP-21 and track the SSH reviewer gateway issue in AP-23.

## 0.5.1 — 2026-12-19

### Fixed

- AP-21 · Align package, lockfile and README versions for the server patch.
- AP-20 · Track current task states and check task identities, prerequisites and TODO in CI.
- AP-19 · Verify Mac checkout parity and distinguish earlier operator acceptance from PR approval.
- AP-18 · Keep the complete import visible and retain recoverable preliminary records.
- AP-17 · Replace the local registration with the verified server task map (schema 2).
- AP-16 · Verify CLI, loopback acceptance and graph lookup from the assigned agent.
- AP-15 · Add a persistent project-specific environment and offline smoke command.
- AP-15 · Track the stabilization plan and deferred live validation.
- Check license notices, media and dependency files in CI. See the [rights review procedure](.github/RIGHTS_REVIEW.md).

## 0.5.0 — 2026-12-03

Local release readiness boundary; no tag or package publication is implied.

### Added

- Locked Python 3.12–3.14 CI, loopback-only offline acceptance, clean install,
  version/dependency consistency, credential-safe wheel/sdist audit and installed
  CLI checks. End-to-end acceptance covers two echo services, synthetic rotation,
  interruption, validated resume and exact three-run comparison.
- User command/migration guide and reproducible release evidence with exact Git
  commit, interpreter/dependency versions and distribution hashes.

- Streamed domain diagnostics preserve normalized HTTP(S) scheme/path/query,
  separate reachability/TLS/HTTP/content criteria and reject 403/407/429 by
  default. Optional status and bounded substring criteria are explicit. Fixed
  workers lazily generate pairs and fsync schema-v1 domain intents/results into
  exclusive journals with terminal/interruption evidence and unknown outcomes.
  Seeded selection records safe target identities for replay with original input;
  credentials, private paths/queries, content and external errors stay out of
  artifacts. Domain failures remain separate from egress observation failures.
  Migration: filter new domain journals by `record_type: domain_result`, use a
  new output path per run, and expect counters from `run_domain_checks()`.
  Bare hosts default to HTTPS without an implicit HTTP downgrade.

- Optional post-measurement `aioproxy enrich RUN` and shared deduplicated geo
  service with independent concurrency, request pacing, retry limits and bounded
  workers. Both legacy checkers defer geo until all proxy sweeps finish; provider
  failures never change successful egress observations.
- Schema-v1 timestamped geo cache snapshots with configurable positive and
  transient negative TTLs, atomic incremental persistence and compatibility
  migration from legacy dictionary/concatenated JSON. Unknown legacy ages stay
  unknown; failed refreshes retain previous positive evidence. Invalid/truncated
  caches are reported and protected from implicit replacement.

- Offline `aioproxy import-curl` streams historical JSONL into exclusive,
  independently validated legacy artifacts with original/journal SHA-256 hashes.
  Curl outcomes, row/iteration, UTC evidence and exact observed sets remain
  available through report/compare; absent protocol, versions, settings,
  logical-probe grouping and completion stay explicitly unknown. Private source
  paths, gateway/endpoint secrets and external errors are omitted or hashed.
  Synthetic regression fixtures and a caller-path offline historical acceptance
  procedure preserve originals without making private journals a CI dependency.

- Offline `aioproxy compare` and `compare_runs()` for arbitrary local journals:
  exact union/intersection, all pairwise additions/not-observed-again, cumulative
  discoveries, run membership counts and descriptive per-network counts. JSON
  includes exact address/range/CIDR delta exports and partial-prefix evidence.
  Strict mode rejects differing or incomplete experiment provenance; exploratory
  mode distinguishes input gateway membership, credential/account, settings,
  engine/software/schema differences from empirical sampling variation. Missing
  observations never imply provider removal. Existing schema-v1 meanings remain
  unchanged; application version is coordinated at this release boundary.

- Offline `aioproxy report` exports canonical IPv4/IPv6 observed inventories,
  inclusive exact ranges and exact CIDRs from validated journal prefixes.
  Numeric ordering, observation/unique counts, UTC observation bounds and visible
  incomplete-run evidence remain distinct from descriptive covering groups and
  optional dated, source-fingerprinted declared inventories. Declaration overlap
  counts use arithmetic without enumerating large allocations; neither covering
  networks nor source claims prove empirical pool membership or completeness.
- Discovery interruption/resume with durable pre-request identities, visible
  unknown outcomes, flushed cancellation evidence and SIGINT/SIGTERM handling.
  Strict pool/source/target/transport/schedule compatibility and a single-child
  claim preserve original journals and link continuation manifests by hashes.
  Cumulative request budgets include uncertain attempts; completed sweep progress
  survives, partial sweeps use new identities, and timed budgets include downtime.
  Read-only resume preview and explicit truncated-tail recovery never repair the
  parent. Legacy result-only journals remain readable and cannot be resumed.
- Bounded `aioproxy discover` repeat/timed profiles with local/stdin input,
  request-free plan preview, explicit rounds/duration/interval/concurrency/RPS
  and actual-request limits shared across pilots, retries and echo endpoints.
  Fair per-entry attempt turns, optional sentinels and mandatory periodic full
  sweeps retain distinct time/connection/configured-session sampling semantics.
  Optional no-growth stopping requires minimum elapsed time and distinct full
  observation windows; failures cannot establish no growth or pool completeness.
  Manifests fingerprint the optional discovery settings, terminal history records
  the stop reason, and stdout reports observed counts without claiming independent
  assignments. Deadlines stop admission and drain calls under transport timeouts.
- Exclusive per-run manifests, append-only attempt/observation envelopes and
  derived summaries through the package history API. Each append is fsynced;
  bounded writer backpressure drains accepted results on cancellation and fails
  waiters on storage errors. Manifests contain normalized public configuration,
  source/settings fingerprints and application/schema/engine versions.
- Read-only streaming journal recovery with disk-backed identity counting,
  explicit completed/interrupted dispositions, safe stop reasons and visible
  missing-terminal, truncated-tail, corruption and unconfirmed-write evidence.
  Cached summaries are rebuildable. No credentials, secret-bearing URLs or
  external error text enter history artifacts; legacy report formats remain
  separate.
- Generic local-path/stdin and explicitly scoped read-only HTTP(S) pool inputs,
  private JSON source configuration and public `--inspect-input` snapshots.
  Source/line membership and cross-source duplicate diagnostics preserve order;
  raw, gateway membership, credential/account and sampling fingerprints remain
  distinct. Refresh never writes source lists; downloads have exact URL grants,
  consumed request budgets, total timeouts and byte limits. Public provenance
  omits private paths, source URLs and account references.
- Shared proxy-only HTTP/HTTPS/SOCKS4/SOCKS5 transport API with explicit local
  versus remote DNS, gateway/local-target IP-family policy, immutable fresh or
  reused connections, connect/read/total timeouts and bounded response bodies.
- Incremental schema-v1 attempt/observation results, classified retry policy,
  separate logical/request/retry counts and credential-safe cancellation
  evidence. Explicit alternate/verification endpoint strategies retain valid
  differing egress IPs; metadata records effective transport/dependency settings.
  Hidden GET retries, redirects, environment routing and decompression are
  disabled. Loopback protocol/TLS acceptance covers routing and accounting.
- Installable `src/aioproxycheck` package, `aioproxy` console command and
  `python -m aioproxycheck` entry point, with shared legacy implementations.
- Frozen, validated schema-v1 proxy/config/probe/attempt/observation/summary
  contracts with credential-safe identities, canonical egress addresses,
  UTC timestamps, separate elapsed durations and explicit historical unknowns.
- Repository contribution, versioning, agent-scope and measurement rules.
- Detailed modernization roadmap and machine-readable dependency backlog.
- Project-scoped skills for measurement development, release work and Paperclip.
- Dedicated Paperclip project/agent registration and verification documentation.
- Standing project-local Git delivery authorization and a scoped Paperclip Codex permission profile.

### Changed

- All assigned project tasks implement and commit directly on local main with
  one active writer; this replaces the earlier focused-branch workflow.

### Fixed

- All checker modules import without running checks or configuring logging;
  help leaves logs untouched. TLS context creation is deferred to runtime.
- Public diagnostics and reports use stable gateway identities without proxy
  credentials. External exception/response text is omitted; reusable authenticated
  URLs require the explicit, exclusive mode-0600 `--export-credentials` operation.
- Invalid CLI/configuration/input exits with status 2 before measurements;
  startup/execution failure exits 1, and interruption exits 130. Legacy entry
  scripts are guarded; forwarded configuration uses an environment variable or
  CLI option. README records report migration and partial-output limits.

- Proxy URL normalization is idempotent, preserves decoded percent-encoded
  credentials and validates schemes, gateway hosts, ports and credentials.
- Structured parser results distinguish ignored lines from invalid input and
  retain line numbers, explicit protocol/DNS intent and duplicate origins.
  Duplicate inputs remain in order. Invalid input now raises a credential-safe
  parse error through the compatibility loader; migration notes are in README.
- Parser regression fixtures use synthetic credentials and documentation hosts
  and addresses.

The coordinated application version is 0.5.0. Artifact schema-v1 meanings are
unchanged; additive tagged records require current readers. See
`docs/release-readiness.md` for migration, validation and delivery limits.
