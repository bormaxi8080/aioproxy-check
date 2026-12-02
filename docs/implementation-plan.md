# aioproxy-check implementation plan

Status: planned. Prepared on 2026-12-02; baseline application version: 0.1.0.
The current bootstrap delivers governance, Codebase verification, dedicated
Paperclip registration and task creation. It does not implement this roadmap.
`docs/backlog.json` is the canonical machine-readable task specification. The
sections below render its task scope and acceptance criteria for review.

## Current baseline and problem

The existing checker normalizes mixed inputs, uses aiohttp/aiohttp-socks,
limits concurrency, retries and aggregates egress IPs. Main execution mixes
transport, enrichment, output and orchestration. Runs overwrite shared files;
there is no durable per-attempt history or built-in multi-run comparison.
Confirmed issues include percent-encoding non-idempotence, import-time log
truncation, socks5h routing ambiguity, credential-bearing diagnostics, duplicate
geo queries and ambiguous domain HTTP success semantics.

Three historical curl measurements used 700 entries and 70,012 attempts each.
Observed unique IPv4 counts: 618, 599, 578. Previous two-run union: 636;
three-run union: 639; common to all: 526. These are observations, not proof of
provider pool completeness. Live input/account details remain private.

## Target boundaries

Retain one CLI application with `check`, `discover`, `compare` and `report`.
Proposed package: `src/aioproxycheck/`, avoiding the legacy filename collision.
Separate parsing/models, sources, transport, runner, history, analysis/reports
and geo enrichment. Keep old scripts as compatible wrappers. Use standard
library dataclasses/ipaddress and append-only JSONL where sufficient. SQLite
may become a rebuildable query index if actual history scale justifies it.
No runtime dependency on Oriol, no provider/task-specific code and no automatic
active rotation calls. Optional curl compatibility must identify its different
transport/version; historical protocol details absent from logs stay unknown.

## Invariants and artifacts

1. Gateway, observed egress and source-declared inventory are separate facts.
2. Logical probes, attempts/retries, unique IPs and timed assignments are separate.
3. TLS verification/proxy routing are explicit; there is no silent direct fallback.
4. Public logs/artifacts contain opaque IDs and redacted endpoints, not credentials.
5. Exact CIDRs expand to precisely the observed set; /24 grouping is descriptive.
6. Not observed again is not removed; sampling/no-growth does not certify completeness.
7. Every run has its own manifest/journal, settings fingerprint and stop disposition.
8. IPv4/IPv6 normalization, timestamp provenance and unknown legacy fields are explicit.

Artifacts: `runs/<id>/manifest.json`, `observations.jsonl`, `summary.json`,
`observed-ips.txt`, `exact-cidrs.txt`, `covering-networks.json`, `errors.json`
and `run.log`. Journal observations are authoritative; reports can be rebuilt.
Manifest stores schema/software/engine versions, sanitized source identity,
DNS/family/connection policy, endpoints, budgets and effective schedule.

## Discovery and comparison design

Repeat profile reproduces bounded round-based experiments. Timed profile uses
an initial full sweep, configured periodic full sweeps and optional faster
sentinel checks. Sentinels never replace periodic full coverage. Rotation period
is configured or estimated with uncertainty, never hard-coded to ten minutes.
Stop on explicit budgets/duration or qualified no-growth after minimum windows;
report the reason without claiming an exhaustive provider inventory.

Endpoint alternation and multi-service verification have different request
budgets. Under request rotation two valid services need not return identical IPs.
Retain observed and independently corroborated evidence separately. Geo lookup
is optional enrichment and must not delay the scheduler's sampling cadence.

Compare arbitrary runs pairwise and cumulatively. Report union, intersection,
new/not-observed-again sets, network groups and settings/pool/engine differences.
Strict mode can reject incompatible experiments; exploratory reports retain
limitations. Historical import is read-only and does not manufacture provenance.

## Delivery order and release boundaries

| Phase | Target | Tasks | Exit condition |
| --- | --- | --- | --- |
| Correctness | 0.1.1 | AP-01, AP-02 | Canonical parsing and safe CLI/logging contracts |
| Foundation | 0.2.0 | AP-03, AP-04, AP-06, AP-05 | Shared contracts, sources and durable attempt history |
| Discovery | 0.3.0 | AP-07, AP-08 | Bounded timed/repeat sampling and audited resume |
| Analysis | 0.4.0 | AP-09, AP-10, AP-11 | Exact reports, N-run comparison and legacy acceptance |
| Diagnostics/readiness | 0.5.0 | AP-12, AP-13, AP-14 | Decoupled enrichment/domain checks and offline release evidence |

Targets are not automatic version bumps. Follow VERSIONING.md at each real
delivery boundary. AP-09 can follow completed history before timed scheduling;
the actual dependency graph, not table order, governs readiness. One dedicated
agent serializes changes to the shared workspace. Backlog assignment does not
authorize automatic feature execution.

## Task specifications


## AP-01 — Make proxy parsing canonical and replace credential-like fixtures

Target: `0.1.1`. Prerequisites: verified project bootstrap.

Scope: `proxy_parser.py`, `tests/test_proxy_parser.py`.


Deliverables:

- Idempotent URL normalization with structured parse diagnostics and input line numbers.
- Validation of schemes, ports, IPv4/IPv6 hosts and credentials; explicit protocol/DNS representation.
- Synthetic example.com and documentation-address fixtures; explicit duplicate-input accounting.


Acceptance:

- Normalizing a supported URL twice gives the same canonical value.
- Already percent-encoded credentials retain their decoded meaning; delimiters inside credentials are handled.
- Invalid ports and unsupported input are distinguished from comments and network failures.
- SOCKS5 remote DNS is represented intentionally; input order/duplicates are reported without silently changing pool semantics.
- Existing documented formats remain compatible or have a documented migration.


Validation:

- Offline parser regression tests, idempotence cases, IPv6 and special-character cases.
- Confirm no real credentials appear in new fixtures or test output.


## AP-02 — Make CLI imports harmless and redact credentials in diagnostics

Target: `0.1.1`. Prerequisites: verified project bootstrap.

Scope: `check_proxies.py`, `utils.py`, `aioproxy_check.py`, `aioproxy_check_forwarded.py`, `tests/`.


Deliverables:

- Logging setup occurs only at an explicit CLI run boundary.
- Redacted public proxy identity in diagnostics; credential-bearing export is an explicit separate operation.
- Documented nonzero exit behavior for invalid configuration and startup failure, with compatibility notes.


Acceptance:

- Importing modules and requesting help do not create or truncate actions.log or run checks.
- A synthetic password never appears in logs, exceptions, normal reports or JSON output.
- CLI execution is guarded in all entry scripts; legacy invocation examples remain supported.
- Input/configuration failure cannot be reported as a successful completed measurement.


Validation:

- Subprocess/import smoke tests in temporary directories.
- Offline credential-redaction and exit-code contract tests.


## AP-03 — Extract a reusable package and define versioned measurement contracts

Target: `0.2.0`. Prerequisites: AP-01, AP-02.

Scope: `pyproject.toml`, `src/aioproxycheck/`, `legacy entry scripts`, `tests/`.


Deliverables:

- Installable src/aioproxycheck package and aioproxy CLI entry point.
- Typed ProxySpec, RunConfig, Probe, Attempt, Observation and RunSummary contracts.
- Schema-versioned serialized records and stable opaque proxy identifiers; no raw credentials in public records.


Acceptance:

- Old scripts route to shared code without a module/package name collision.
- Importing the package has no filesystem or network side effects.
- UTC wall timestamps and monotonic durations have separate purposes.
- Contract validation rejects malformed records and distinguishes optional/unknown historical fields.


Validation:

- Locked-environment install/import and console-entry tests.
- Model serialization/validation and legacy CLI compatibility tests.


## AP-04 — Unify transports and record every actual network attempt

Target: `0.2.0`. Prerequisites: AP-03.

Scope: `src/aioproxycheck/transport.py`, `transport tests`.


Deliverables:

- Shared HTTP/HTTPS/SOCKS4/SOCKS5 transport with explicit DNS and IP-family policy.
- Configurable connect/read/total timeouts, response-size limits and fresh/reused connection policy.
- Structured error stages and separate logical probes, retries and actual request counts.


Acceptance:

- No direct-network fallback occurs after a proxy failure; environment proxy behavior is explicit.
- SOCKS5 remote/local DNS and socks5h input reach the intended transport.
- Fresh-connection discovery is testable; reuse for other modes cannot silently alter a run.
- Retryable errors are classified; auth/configuration failures are not blindly retried.
- Multiple IP services have explicit alternate/verification strategies; different valid IPs under request rotation are retained.
- Transport/version/protocol settings are written to metadata; optional curl compatibility is specified separately.


Validation:

- Local fake HTTP/SOCKS services and deterministic timeout/error tests.
- Retry accounting, no-fallback, DNS routing and response-size tests; no public probes in CI.


## AP-05 — Add append-only run history and durable incremental output

Target: `0.2.0`. Prerequisites: AP-04, AP-06.

Scope: `src/aioproxycheck/history.py`, `measurement schemas`, `history tests`.


Deliverables:

- Unique run directory containing manifest.json, observations.jsonl and derived summary.
- Single-writer append-only attempt journal and explicit running/completed/interrupted disposition.
- Manifest records normalized configuration, input/settings fingerprints, engine and schema versions.


Acceptance:

- A second run never overwrites a previous run or its logs.
- Every completed attempt, including retries and failures, is durably representable.
- Summary can be rebuilt from the journal; a truncated tail is reported rather than silently accepted as complete.
- Credentials, API tokens and secret-bearing source URLs are absent from shared artifacts.
- Bounded writer backpressure prevents unbounded in-memory result accumulation.


Validation:

- Rebuild/equivalence, cancellation, truncated-tail and writer-failure tests.
- Synthetic secret scanning of all produced artifacts.


## AP-06 — Introduce generic pool inputs, identity and provenance snapshots

Target: `0.2.0`. Prerequisites: AP-03.

Scope: `src/aioproxycheck/sources.py`, `input configuration`, `source tests`.


Deliverables:

- Input from arbitrary local paths and stdin, with optional configured read-only URL sources.
- Pool identifier, sanitized provenance, source membership mapping and duplicate diagnostics.
- Canonical configuration supports provider/zone labels and credential references without task-specific behavior.


Acceptance:

- The utility does not import Oriol runtime or hard-code cl-005/Kuvalda.
- Equivalent input ordering can be recognized while raw snapshot changes remain visible.
- Pool membership, credential-account reference changes and sampling settings are distinguished for comparisons.
- Source refresh never overwrites a caller-owned proxy list implicitly.
- Live source access occurs only within the authorized run scope.


Validation:

- File/stdin, ordering, duplicates and secret-redaction tests.
- Mocked source-change and download-failure tests.


## AP-07 — Implement repeat and timed discovery with explicit budgets

Target: `0.3.0`. Prerequisites: AP-05.

Scope: `src/aioproxycheck/runner.py`, `CLI discovery options`, `scheduler tests`.


Deliverables:

- Repeat and timed profiles with rounds/duration/interval/concurrency/RPS/max-request limits.
- Per-proxy scheduling, optional sentinel checks and mandatory periodic full sweeps.
- Plan preview and stop reason; minimum observation windows before optional no-growth stopping.


Acceptance:

- One hundred fresh connections are not described as one hundred independent IP assignments.
- Time-based, connection-based and configured session behavior retain distinct semantics.
- A sentinel group is an optimization and never the sole completeness criterion.
- Request budgets include all endpoints, retries and pilot probes.
- No-growth stopping cannot finish before configured minimum duration/full windows.
- Interval and expected rotation period remain configuration; no built-in ten-minute provider rule.


Validation:

- Virtual-clock tests for ten-minute synthetic rotations and request-rotating pools.
- Budget, fairness, full-sweep and endpoint-strategy tests.


## AP-08 — Support interruption and validated resume without hiding duplicate attempts

Target: `0.3.0`. Prerequisites: AP-07.

Scope: `runner/history resume path`, `CLI resume contract`, `resume tests`.


Deliverables:

- Graceful cancellation flushes completed observations and preserves interruption metadata.
- Resume checks pool/configuration compatibility and accounts for remaining budgets.
- In-flight unknown attempts are explicit; reissued requests receive auditable identities.


Acceptance:

- Resume never silently changes the pool, transport, DNS or IP-family semantics.
- Completed observations are not lost; repeated requests are not advertised as exactly-once execution.
- Interrupted and completed runs are distinguishable by offline report tools.
- Cancellation does not start another sweep or exceed the configured retry budget.


Validation:

- Crash-point, signal/cancel, tail-recovery and budget-reconciliation tests.


## AP-09 — Generate exact IP/CIDR inventories and separate covering networks

Target: `0.4.0`. Prerequisites: AP-05.

Scope: `src/aioproxycheck/analysis.py`, `src/aioproxycheck/reports.py`, `CIDR tests`.


Deliverables:

- Canonical IPv4/IPv6 observed inventories, exact inclusive ranges and exact CIDRs.
- Separate covering-network grouping and optional source-declared ranges with provenance.
- Numeric address ordering and counts of observations versus unique addresses.


Acceptance:

- Expanding exact CIDRs yields exactly the observed IP set, with no additional or missing addresses.
- IPv4/IPv6 are processed separately and equivalent textual IPv6 forms deduplicate.
- Observed .0/.255 addresses are preserved; host-only iteration is not used to drop them.
- A /24 grouping or ASN allocation is never labeled as proven pool membership.
- Declared inventory coverage is separated from empirical sampling and dated/source-scoped.


Validation:

- Set-equivalence, boundary, disjoint-range, mixed-family and canonicalization tests.


## AP-10 — Compare multiple runs and explain compatibility and missing observations

Target: `0.4.0`. Prerequisites: AP-09.

Scope: `analysis comparison module`, `compare CLI`, `comparison tests`.


Deliverables:

- Pairwise intersection/additions/not-observed-again and arbitrary-run union/intersection/membership counts.
- Per-network counts, cumulative discoveries and exact delta exports.
- Comparison metadata identifies pool/settings/engine/schema differences and incomplete runs.


Acceptance:

- Not observed again is never automatically classified as removed from the provider pool.
- Pool membership changes are distinguished from sampling variation.
- Strict compatibility can reject mismatched experiments; exploratory comparison reports limitations.
- All exported deltas reconcile with set identities and totals.


Validation:

- Synthetic two/three/N-run set identities, incompatibility and interrupted-run tests.


## AP-11 — Import the three historical curl journals with explicit unknown metadata

Target: `0.4.0`. Prerequisites: AP-10.

Scope: `legacy observation importer`, `import validation`, `historical acceptance procedure`.


Deliverables:

- Read-only adapter for row/iteration/endpoint/gateway/time_utc/duration/curl_code/http_status/ip/error records.
- Import records original file hashes and known curl provenance without inventing absent settings.
- Local acceptance against operator-supplied historical logs; synthetic fixtures in Git.


Acceptance:

- Original historical files remain unchanged.
- The known run IP counts reproduce 618, 599 and 578.
- Union of all three reproduces 639; intersection of all three reproduces 526.
- Run three versus prior union reproduces exactly 3 new addresses.
- Temporary original paths are not required at runtime or in public automated tests.
- Historical network protocol/version fields not recorded by the old checker remain unknown.


Validation:

- Synthetic importer tests and a separately authorized offline acceptance using private local journals.


## AP-12 — Decouple geolocation enrichment and add cache freshness

Target: `0.5.0`. Prerequisites: AP-05.

Scope: `src/aioproxycheck/geo.py`, `cache migration`, `geo tests`.


Deliverables:

- Deduplicated IP enrichment with independent rate/concurrency controls.
- Timestamped cache entries, configurable TTL and separate transient negative-cache policy.
- Compatibility reader/migration for existing cache formats; discovery can run without geolocation.


Acceptance:

- Several proxies sharing one egress IP do not cause duplicate simultaneous country lookups.
- Geo API failures do not turn a successful egress observation into proxy failure.
- Slow enrichment does not control the timing of scheduled proxy sweeps.
- Cache updates preserve valid prior entries on interruption.


Validation:

- Mocked rate-limit, shared-IP, TTL, negative-cache and migration tests.


## AP-13 — Stream domain diagnostics with explicit reachability and HTTP criteria

Target: `0.5.0`. Prerequisites: AP-05.

Scope: `domain diagnostics`, `domain input parser`, `domain tests`.


Deliverables:

- Normalize hostnames and full URLs while preserving intended scheme/path.
- Separate connection/TLS reachability, HTTP status and expected-response evaluation.
- Bounded generation of proxy/domain pairs and incremental journal output.


Acceptance:

- 403/407/429 are not silently reported as successful content access.
- https:// input never becomes https://https:// input.
- A large Cartesian product is not preallocated in memory.
- Optional random selection records its seed and selected targets for reproducibility.
- Domain failures remain separate from egress-IP service failures.


Validation:

- Local/mock endpoint status, URL normalization, streaming-memory and interruption tests.


## AP-14 — Complete CI, release checks, documentation and offline end-to-end acceptance

Target: `0.5.0`. Prerequisites: AP-08, AP-11, AP-12, AP-13.

Scope: `.github/workflows/`, `scripts/`, `README.md`, `CHANGELOG.md`, `packaging and release docs`.


Deliverables:

- Locked Python 3.12+ install and offline test workflow for pull requests.
- Version consistency, distribution/install/CLI smoke and credential-safe artifact checks.
- User documentation for check/discover/compare/report and migration from legacy commands.


Acceptance:

- Offline end-to-end covers two IP services, synthetic rotations, interruption, resume and three-run comparison.
- CI never contacts public proxies, provider APIs or geolocation services.
- Release readiness records migration notes, test evidence and exact commit.
- Publication/tag/push/merge occurs only when authorized by the current delivery task; this issue alone does not publish.


Validation:

- Clean locked install, complete offline suite, built distribution install and CLI smoke.
- Document actual supported interpreter/dependency versions; do not silently refresh unrelated dependencies.

## Operational checks before activation

Require a real completed Paperclip smoke issue with agent-authored evidence,
not only registration or a successful hello. Verify exact repository identity,
instruction loading, native MCP/CLI graph lookup and coverage, offline tests,
company/project bounds and unchanged source files. Record the result in
`docs/integration-verification.md`. Validate saved task owners, initial plan
documents and real blocker relationships against `docs/backlog.json`.

## Completion criteria for the modernization

Each activated task meets its own acceptance and meaningful offline checks.
The final suite uses virtual clocks/local protocol stand-ins, locked packaging
and synthetic data. Optional private historical acceptance reproduces the known
counts without committing raw journals. A live provider verification, remote
push, tag, GitHub release or package publication requires its own task scope.
