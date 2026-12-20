# aioproxy-check

Async proxy list checker for HTTP, SOCKS4, and SOCKS5 proxies.

Current package version: `0.5.2`.

The installed checker is `aioproxy`; `check_proxies.py` is a compatibility wrapper. It normalizes mixed proxy list formats, checks proxy egress IPs asynchronously, optionally resolves country codes, stores reusable geolocation cache, and can run extra domain availability checks through working proxies.

## Install

Create a Python 3.12 virtual environment and install dependencies with `uv`:

```bash
uv venv --python 3.12
uv sync --locked
uv run python --version
uv run aioproxy --help
```

To recreate the local virtual environment:

```bash
uv venv --clear --python 3.12
uv sync --locked
```

Alternatively, install from `requirements.txt` in an existing Python 3.12 environment:

```bash
python -m pip install -r requirements.txt
python -m pip install --no-deps .
```

The installable package is `aioproxycheck` under `src/`. The console command
`aioproxy` and `python -m aioproxycheck` accept the same arguments as
`check_proxies.py`; for example,
`uv run aioproxy my_proxies.txt --no-resolve-location`.
`aioproxy --version` reads installed package metadata.
All three legacy scripts remain supported from the source checkout and route
to shared package implementations. There is no `aioproxy_check` package name
collision. Importing package modules or requesting help performs no checks and
does not configure logging or create output files.

See the [command guide](docs/commands.md) for basic checking, discovery,
interruption/resume, reports and multi-run comparison, and
[0.5.0 migration/release readiness](docs/release-readiness.md) for contract changes,
supported interpreters, offline evidence and publication limits.

### Measurement contracts

`aioproxycheck` exports frozen typed `ProxySpec`, `RunConfig`, `Probe`, `Attempt`,
`Observation` and `RunSummary` records. Their `to_dict()`/`to_json()` methods
write tagged `record_type` and `schema_version: 1` records; matching
`from_dict()`/`from_json()` methods reject unsupported schemas, unknown fields,
missing required fields, malformed values and inconsistent attempt totals.
These are shared by the transport and durable history APIs; the
legacy text/JSON report formats have not become schema-v1 journals.

`ProxySpec.from_url(private_url)` derives a stable opaque `proxy_id` from the
canonical connection URL and stores only gateway/protocol/DNS fields. Private
URLs remain caller-owned. Different authenticated assignments retain distinct
identities; these deterministic IDs are pseudonyms, not a credential vault.
Gateway addresses, observed egress IPs and provider-declared inventory have
separate meanings. Public endpoint fields accept HTTP(S) origins only; private
paths, queries and authentication stay outside these records. An optional
opaque `endpoint_id` distinguishes private target configurations.

Wall timestamps are timezone-aware UTC and serialize with `Z`. Monotonic
elapsed seconds are nonnegative and independent of wall-clock adjustments.
Optional historical timestamps, durations, outcomes and transport settings
remain `None`/JSON `null` when unknown, including after deserialization; no
engine, DNS or protocol defaults are invented. An `Attempt` represents an
actual request, a `Probe` represents a logical check and an `Observation`
contains a canonical IPv4/IPv6 egress value. `RunSummary` counts logical probes,
actual attempts, successful/failed/unknown outcomes and unique observed IPs
separately. None of these counts establishes independent assignments or a
complete provider pool.

### Bounded repeat and timed discovery

`aioproxy discover` uses the shared transport and durable run journal. Supply
local/stdin pool input, explicit echo endpoints and an actual-request budget.
Use `--plan` first to inspect the effective schedule without opening a network
session or creating files. Preview reads local input; URL source downloads are
not supported by this command. These examples illustrate configuration only;
running discovery requires authorization for the chosen targets and budget.

```bash
aioproxy discover /private/input/proxies.txt --endpoint https://echo.example.com/ip \
  --profile repeat --rounds 100 --interval 2 --concurrency 10 --rps 5 \
  --max-requests 500 --plan
aioproxy discover /private/input/proxies.txt --endpoint https://echo.example.com/ip \
  --endpoint https://second.example.com/ip --endpoint-strategy verify \
  --profile timed --duration 1800 --interval 30 --full-sweep-interval 300 \
  --sentinel-count 2 --expected-rotation 600 --rotation-behavior time \
  --max-requests 500 --plan
```

Repeat runs perform `--rounds` full sweeps. Timed runs require `--duration`,
start with a full sweep and keep `--full-sweep-interval` mandatory even when
the first `--sentinel-count` input entries are sampled more frequently at
`--interval`. With zero sentinels only full sweeps run. Duplicate input entries
remain separate scheduling entries. `--pilot-rounds` adds initial full pilot
sweeps; pilots consume the same duration, RPS and request budget. Pilot rounds
do not replace the scheduled full sweeps or qualify as no-growth windows.

Concurrency bounds active iterator/request work. Entries get a first attempt
before any entry advances its retry or secondary-endpoint turn in each sweep.
Global `--rps` spaces **all** engine calls; `--max-requests` includes retries,
all echo services and pilots, including failed calls. `alternate` stops on the
first successful service after configured retries/fallback; `verify` visits
every service and preserves differing valid IPs under request rotation.
The budget can stop partway through a sweep or service verification.

Intervals use sweep start times, and slow timed sweeps skip missed ticks without
catchup bursts. Duration stops admission of new requests, then drains admitted
calls under their transport timeouts. Runtime can therefore exceed the sampling
duration. Connect/read/total timeouts, retries/backoff, response size, IP family
and fresh/reused connection policy have explicit CLI options; see
`aioproxy discover --help`. TLS verification and explicit proxy routing remain
enabled. Geolocation and domain checks do not run in this scheduler.

`--rotation-behavior unknown|time|connection|session` records the experiment's
assumption separately from `--connection-policy fresh|reuse`. A fresh connection
does not establish a new independent assignment under time rotation. Session
behavior requires a nonsecret `--session-label` describing the session already
configured in the private pool; the checker does not generate session credentials
or call provider rotation APIs. `--expected-rotation` is optional configuration
in seconds, with no built-in ten-minute provider rule or inferred independence.

Optional `--no-growth-sweeps N` requires a positive `--min-duration` and at least
`--min-full-windows` (default two) distinct full observation windows. At least
that many complete window durations must also elapse before no-growth stopping. Windows
use `--expected-rotation` when provided, otherwise the full-sweep interval for
timed runs or interval for repeat runs. Only sweeps with a successful egress
observation for every entry qualify. Growth is tracked per input entry, includes
sentinel discoveries since the preceding full sweep, and resets the quiet count;
failed or partial sweeps cannot establish no growth. Explicit duration/request/
round limits still stop the run even when the minimum window conditions are unmet.
No-growth and sentinel stability never establish complete provider inventory.

Without `--plan`, the command creates a unique `.local/runs/run-...` directory
(override with `--history-root`). The schema-v1 manifest has an optional tagged
`discovery` contract included in its settings fingerprint; older manifests
without that field retain their original fingerprint/meaning. The terminal
journal and rebuilt summary retain `rounds`, `duration`, `max_requests` or
`no_growth` as the stop reason. JSON stdout also reports actual attempts, per-entry
counts, started/successful full sweeps and sampled/elapsed observation windows,
with `independent_assignments: null` and
`completeness: "observed_sample_only"`. Preview and normal artifacts omit private
proxy credentials and echo URL paths/queries.

### Interruption and resume

SIGINT exits 130 and SIGTERM exits 143 after cancelling the current work and
draining accepted journal writes. Cancellation admits no further retries or
sweeps. Every discovery request first commits a `journal_intent` with its opaque
attempt/probe identity, target, retry number and effective transport settings.
Its `journal_attempt` resolves that same identity. A crash or cancellation can
leave an unknown outcome; even a reservation cancelled before the socket call
consumes the request budget conservatively. No exactly-once execution is claimed.

Repeat the original command's complete inputs/options and add the interrupted
run directory (private URLs and credentials must be supplied again):

```bash
aioproxy discover pool.txt --endpoint https://echo.example.com/ip \
  --rounds 5 --max-requests 100 --resume .local/runs/run-EXAMPLE --plan
# Remove --plan to claim the parent and create a new continuation run.
```

Resume rejects changed source locators/bytes, ordered pool entries, credentials/
account references, labels, targets/strategy, schedule/budgets, DNS/protocol,
family, connection policy, timeouts, retries and software/engine versions.
Identical input reread timestamps may differ. Active writers, completed runs,
corrupt journal records and old result-only journals are rejected. An incomplete
last line can be recovered as an explicitly flagged prefix; original manifest,
journal and observations remain unchanged. Read-only `--plan` checks compatibility
and reports remaining requests/duration without claiming or creating files.

The continuation manifest's tagged `resume` contract identifies and hashes its
parent manifest/journal, carries cumulative spent requests (including unknowns),
completed rounds/pilots and the original UTC start. Request limits apply across
the entire chain. Timed duration includes downtime since that start, using UTC
on resume and a monotonic deadline during execution; a wall clock before the
original start is rejected. Resumption requires a trustworthy system clock.
Completed sweeps are retained; a partial sweep is reissued with new logical
probe and attempt IDs and its own bounded per-endpoint retries. Repeated requests
remain auditable across the linked runs. No-growth evidence starts afresh and
the first timed continuation sweep covers the entire pool.

Each summary counts its own run's observations; discovery stdout's
`actual_attempts` includes cumulative reservations, while `prior_attempts`
identifies the inherited portion. Per-entry/window counters describe the current
continuation. The interrupted parent and its unknowns remain visible even if
the child completes. Keep all linked run directories for later analysis.

A POSIX advisory journal lock rejects an active writer. An exclusive
`resume-claim.json` in the parent identifies its single continuation and prevents
spending a parent's remaining budget twice. If a process/storage failure occurs
after claiming but before child creation, the claim remains and automatic retry
is refused: inspect the claim's child ID and surviving artifacts before any
operator recovery. Normal continuation resumes the child, never its claimed
parent. Copying/editing artifacts or removing claims bypasses this local guard.

### Pool inputs and provenance

The installed CLI and both list-checking legacy scripts accept an arbitrary
relative/absolute input path or `-` for stdin. A bare name first selects an
existing file in the working directory, then falls back to `proxy/<name>`.
An explicit path is never reduced to its basename. `--inspect-input` prints a
public schema-v1 pool snapshot and exits before proxy checks, logging or output
creation:

```bash
uv run aioproxy /private/input/proxies.txt --inspect-input
cat /private/input/proxies.txt | uv run aioproxy - --inspect-input
uv run aioproxy --source-config .local/pool.json --inspect-input
```

Private pool configuration uses this shape (relative file paths resolve beside
the JSON file). Source IDs, pool IDs and provider/zone labels must be nonsecret
tokens. Credential references identify caller-managed accounts; the loader
does not retrieve credentials or import another application's runtime.

```json
{
  "schema_version": 1,
  "pool_id": "example-pool",
  "provider_label": "example-provider",
  "zone_label": "example-zone",
  "sources": [
    {"source_id": "local", "kind": "file", "location": "lists/proxies.txt",
     "default_scheme": "http", "credential_ref": "example-account"},
    {"source_id": "pipe", "kind": "stdin", "location": "-"}
  ]
}
```

Optional `kind: "url"` sources accept HTTP(S) URLs, including private paths or
signed queries; URL userinfo and fragments are rejected. Configuration alone
does not permit a request. `--allow-source-url SOURCE_ID` explicitly grants one
GET for that source in this invocation; repeat the option for other source IDs.
The default scope is at most one request per granted source, 10 seconds total
per request and 16 MiB per source. URL reads verify TLS, ignore environment
proxies, reject redirects/compression and do not retry. Failed reads consume
their request budget. Input inspection with URL grants still downloads those
sources. This feature does not itself authorize an agent to access live sources.

The package API is `await aioproxycheck.sources.load_pool(PoolConfig(...))`.
Pass a binary/text `stdin` stream when embedding it. URL reads require a
caller-authorized `SourceAccess` containing exact private URLs, a run ID,
request budget and total request timeout; its budget is shared across refreshes.
`max_bytes` bounds each source. Every refresh returns a new `LoadedPool` without
writing files or caching downloads over input lists. Failures raise safe
`SourceError` messages and return no partial replacement. Invalid input lines
remain diagnostics in the API snapshot; CLI measurements reject invalid/empty
inputs with exit 2. The raw routing URLs are private `LoadedPool.routing_urls`;
only its `snapshot.to_json()` is intended for normal artifacts.
The CLI rejects input/configuration paths that coincide with its output paths
before logging or measurements can overwrite them.

Snapshots preserve source/line membership, canonical proxy order, cross-source
duplicate origins, skipped/invalid diagnostics, byte counts and UTC read times.
Duplicates remain separate entries. Provenance stores hashes of source
locations and exact bytes; it omits paths, source URLs and account references.
Comparison evidence is separate:

| Field | Meaning |
| --- | --- |
| `sources[].raw_fingerprint` | Exact bytes; changes with order, comments, whitespace or credentials |
| `membership_fingerprint` | Sorted gateway/protocol/DNS identities, preserving duplicate multiplicity |
| `credential_fingerprint` | Sorted gateway, authenticated proxy ID and hashed account-reference assignments |
| `configuration_fingerprint` | Pool ID and provider/zone labels |
| `sampling_fingerprint(RunConfig)` | Measurement settings, excluding run ID, pool ID and proxy membership |

Equivalent reordering retains membership and credential fingerprints while
remaining visible in raw source snapshots and line order. Credential/reference
changes can be distinguished from gateway membership and sampling changes.
Fingerprints and public proxy IDs are deterministic pseudonyms, not encryption;
keep private input/configuration and routing objects out of shared artifacts.
Source membership describes configured gateways, not observed egress or proven
provider inventory. The history API embeds these public snapshots in per-run
manifests.

### Shared transport API

`aioproxycheck.transport` provides `Transport`, immutable `TransportSettings`,
private `Endpoint` routing and `AttemptResult`. This package API supplies the
new measurement pipeline; legacy CLI checks still use their existing transport
until the scheduled runner integration. It makes no requests on import.

Create one `Transport(private_proxy_url, settings)` per proxy and use it as an
async context manager. Pass a schema-v1 `Probe` and a nonempty tuple of
`Endpoint(private_target_url)` objects to `transport.probe(...)`. The probe's
proxy ID and first endpoint origin must match the transport/endpoint tuple.
Each yielded result contains an `Attempt`, an optional `Observation`, a
`retryable` flag and the endpoint-local `retry_number` (zero for the first
request). Persist each result before requesting the next one. Closing the
iterator stops further requests; the caller owns scheduling and budgets.

- Supported routes: HTTP/HTTPS proxies and SOCKS4/SOCKS5. `socks5` resolves
  target names locally; `socks5h` passes names to SOCKS5 for remote resolution.
  HTTP/HTTPS target DNS belongs to the proxy. There is no direct fallback,
  environment proxy selection, cookie state, redirect following or hidden GET
  retry. TLS verifies certificates and hostnames, including CONNECT tunnels.
- `ip_family` is `auto`, `ipv4` or `ipv6`. It selects gateway sockets and local
  SOCKS target DNS. For proxy/remote DNS, target family remains proxy-selected;
  this limitation is explicit in `target_family_policy` metadata. Literal
  gateways/local targets incompatible with the family are rejected. SOCKS4
  targets are IPv4. Observed egress family is separate evidence, not inferred
  from the gateway family. The SOCKS adapter selects one resolved gateway
  address per attempt; `auto` does not promise multi-address failover.
- `connection_policy` defaults to `fresh` (connection closed after a request).
  Choose `reuse` explicitly for checks that allow pooling. Settings cannot be
  changed through the public API while a session is active. Fresh connections
  do not prove independent egress assignments under time rotation.
- Defaults: connect 5 s, read inactivity 5 s, total 10 s per attempt, 65,536
  response bytes, one additional retry per endpoint and 0.2 s fixed backoff.
  Connect covers connection queue/setup; total bounds the whole engine call,
  not a multi-endpoint logical probe. Body reading is capped incrementally,
  requests advertise identity encoding and automatic decompression is disabled.
  Plain IP and JSON `ip`/`origin`/`query` values must contain one valid IP.
- `strategy="alternate"` tries endpoints in order until a valid IP; failures
  can advance to the next endpoint after eligible retries. `strategy="verify"`
  visits every endpoint and retains all valid IPs, even when services return
  different addresses under request rotation. Matching addresses may provide
  corroboration, but verification does not require equality. Authentication,
  configuration and TLS errors stop the probe. Transient connection/DNS/read/
  timeout errors and HTTP 408/425/429/500/502/503/504 are retryable; invalid
  responses, redirects and other HTTP errors are not retried at that endpoint.
- `transport.counts` separates logical probes, actual request attempts, retries,
  successful/failed and unknown outcomes. A request attempt includes failed
  connection setup; protocol setup such as SOCKS authentication and HTTP
  CONNECT is part of that attempt. Another endpoint's first call is an attempt,
  not a retry. Cancellation propagates as `TransportCancelledError` (an
  `asyncio.CancelledError`) with a safe `.result` recording an unknown outcome;
  no further requests start. The caller must persist that evidence.

`transport.metadata(endpoints=targets, strategy=...)` returns effective engine
and dependency versions, HTTP version, proxy protocol/scheme, DNS, family,
connection policy, timeouts, byte limits, retry and routing policies, endpoint
origins and opaque target IDs. Attempts carry their own effective transport
identity, UTC start time and monotonic duration. Target paths/queries, proxy
credentials, response bodies and external exception messages are omitted from
public records and representations. Private URLs remain caller-owned.
Persist yielded results with the history API below. Existing schema-v1 records
retain their meaning; history introduces separate schema-v1 record tags.
Application 0.5.0 coordinates the release boundary; no tag or publication is implied.

The implementation uses pinned aiohttp/aiohttp-socks/python-socks adapters for
retry control, DNS and socket integration. Re-run transport acceptance when
upgrading those dependencies. Offline tests use loopback HTTP/SOCKS servers;
TLS tests generate ephemeral certificates with `openssl` and skip explicitly
if that executable is unavailable. No curl engine is enabled: future optional
curl compatibility must use a separate engine/version/protocol identity,
request accounting and TLS/DNS/connection settings, with its own offline
acceptance. Historical missing curl settings remain unknown.

### Durable history API

`aioproxycheck.history.RunHistory` creates an exclusive `runs/<run_id>/`
containing `manifest.json`, `observations.jsonl`, `summary.json` and `run.log`.
Supply a fresh opaque run ID (for example `"run-" + uuid4().hex`); an existing
run directory is rejected without changing any previous files. This API is
available to package callers; the legacy CLI retains its documented output
files. The discovery CLI uses the interruption/resume contract documented above.

```python
from uuid import uuid4
from aioproxycheck import RunConfig, Probe
from aioproxycheck.history import RunHistory
from aioproxycheck.transport import Endpoint, Transport, TransportSettings

# loaded_pool is returned by await sources.load_pool(...).
settings = TransportSettings(retries=1)
endpoints = (Endpoint("https://echo.example.com/ip"),)
config = RunConfig(
    run_id="run-" + uuid4().hex,
    proxy_ids=tuple(p.proxy_id for p in loaded_pool.snapshot.proxies),
    endpoints=tuple(e.origin for e in endpoints),
)
history = await RunHistory.create(
    "runs", config, loaded_pool.snapshot,
    settings=settings, endpoints=endpoints, queue_size=64,
)
async with history:
    for index, private_url in enumerate(loaded_pool.routing_urls):
        async with Transport(private_url, settings) as transport:
            probe = Probe(
                run_id=config.run_id, probe_id=f"probe-{index}",
                proxy_id=transport.proxy.proxy_id, endpoint=endpoints[0].origin,
                endpoint_id=endpoints[0].endpoint_id,
            )
            async for result in transport.probe(probe, endpoints):
                await history.append(result)
```

History normalizes `RunConfig` to the supplied effective transport policy,
engine/version and pool identity; `history.manifest.config` is the resulting
configuration. Proxy IDs must match the snapshot in order, including duplicates.
The manifest records the public source snapshot, application/schema/dependency
versions, endpoint strategy, origins and opaque target IDs, verified TLS,
DNS/protocol/family/connection policy, timeouts, response limits and retries.
Input fingerprints cover source locators and exact input bytes. Settings
fingerprints exclude run ID/pool assignments and include the complete public
transport policy, including target identity. Public labels/IDs are caller-chosen
nonsecret identifiers. Private routing/source URLs, target paths/queries,
account references, exception text and response bodies are never serialized.

The append-only journal uses schema-v1 `journal_attempt` envelopes: sequence,
`Attempt`, optional `Observation`, retry eligibility and endpoint-local retry
number. The attempt and observation share one newline-terminated record.
Each awaited append returns only after flush and `fsync`; it is the producer's
backpressure barrier before issuing another request. The queue defaults to 64
results plus one active disk write. Callers must bound producer concurrency and
await appends, rather than spawning unlimited producer tasks. Temporary SQLite
identity indexes keep deduplication/counting on disk; they are not authoritative
run artifacts and no dependency is added. Duplicate attempt IDs, mismatched
run/proxy/transport/target identities and sequence gaps are rejected.

Normal context exit drains accepted writes, appends a durable `journal_end`
record and atomically replaces the manifest/derived summary with `completed`.
Exceptional/cancelled exit records `interrupted` and a safe stop reason; explicit
`await history.close(disposition="interrupted", stop_reason="cancelled")` is
also supported. Cancellation during append/close drains owned writes before
propagating. Persist `TransportCancelledError.result` when handling a cancelled
in-flight request: its outcome remains unknown, never a successful/failed
request or an independent IP assignment. Unknown attempts force interruption.
Resume/reissue is explicit through `RunHistory.resume_from`; it never truncates
or repairs the parent. `inspect_resume` performs read-only validation.

`rebuild_summary(run_directory)` reads the manifest and streams the journal,
ignoring cached `summary.json`. It returns `RebuiltHistory(summary, issues,
valid_records)` without changing files. Summary counts distinguish logical
probes, actual successful/failed/unknown attempts and unique canonical egress
IPs. It stops at the first invalid/duplicate/out-of-order/oversized record;
reports are explicitly partial. A final line without a newline is
`truncated_tail`, even if it parses as JSON. A run without terminal evidence is
an interrupted snapshot with `missing_terminal_record` and unknown end time
and duration; a still-active writer's running manifest is not proof of a clean
finish. The terminal record can confirm completion despite a stale running
manifest after a crash. A known terminal-write failure recorded in an
interrupted manifest instead yields `completion_not_confirmed`. Writer failures
fail waiting producers and close, and never report an acknowledged completion.
On storage failure even interruption metadata may be unwritable; the error and
surviving journal prefix remain the evidence. Durability assumes a filesystem
that honors `fsync` and atomic replacement; no exactly-once network execution
or recovery of unpersisted in-flight requests is claimed.

Existing result-only schema-v1 journals retain their meaning and remain readable.
New discovery manifests set `durable_intents: true` and introduce separate
schema-v1 `journal_intent`/`journal_sweep` tags. Completed sweep records retain
round/pilot progress. Old readers reject these tags and must be upgraded; old
journals cannot be silently promoted to resumable journals because they lack
durable evidence of in-flight requests. Manifest additions are optional and do
not change existing settings fingerprints. Resume metadata has its own tagged
contract, and the child's parent hashes preserve its provenance.

## Offline exact inventory report

```bash
uv run aioproxy report .local/runs/run-EXAMPLE > .local/inventory.json
uv run aioproxy report .local/runs/run-EXAMPLE --ipv4-prefix 24 --ipv6-prefix 48
```

`report` reads a local manifest and the journal's validated prefix, ignores the
cached summary, and prints a schema-v1 `inventory_report` JSON object on stdout.
It performs no network requests and writes no files itself. The Python API is
`aioproxycheck.reports.inventory_report(run_directory)`. For address iterables
without a journal, use `aioproxycheck.analysis.observed_inventory(values)`.

`observed.ipv4` and `observed.ipv6` contain numerically sorted canonical
`addresses`, maximal inclusive `exact_ranges`, and `exact_cidrs`. Expanding the
exact CIDRs with ordinary network iteration reproduces exactly the observed set;
do not use `.hosts()`, which can drop observed boundary addresses. Equivalent
IPv6 spellings deduplicate. Observation counts include repeated evidence; unique
address counts do not. Neither is a count of independent IP assignments.

`covering_groups` are separate descriptive networks (defaults IPv4 /24 and IPv6
/64). Their unobserved addresses are not empirical pool members. The report
retains UTC observation bounds, unknown timestamp counts, source/settings
fingerprints, engine identity, summary disposition and `journal_issues`.
Interrupted, active and corrupt histories yield explicitly partial prefix reports
with exit 0; inspect disposition and issues before using them. Unreadable history
exits 1; invalid settings or declaration input exits 2. A resumed child includes
only its own journal, so its parent is never silently added to the observed set.
Memory scales with unique addresses; declared networks are counted arithmetically.

Optionally pass `--declared-inventory .local/declaration.json` (repeatable).
Declarations are supplied locally and never downloaded or treated as verified
observations. Each file has this strict tagged shape:

```json
{
  "schema_version": 1,
  "record_type": "declared_inventory",
  "pool_id": "synthetic-pool",
  "source_id": "provider-snapshot",
  "source_fingerprint": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "declared_at": "2026-01-01T00:00:00Z",
  "cidrs": ["192.0.2.0/24", "2001:db8::/32"]
}
```

Use the run's actual public pool ID and a SHA-256 fingerprint of the declaration's
source bytes. `source_id` is a nonsecret label; keep private URLs, paths and account
data out of this file. The date is the UTC time of the source claim. CIDRs must
have zero host bits. Mixed address families are supported and overlapping ranges
count once. `declared_inventories` retains this dated provenance separately and
reports observed unique addresses inside/outside the claim and declared addresses
not observed. These differences do not establish provider removal or sampling
completeness. Existing journal schemas keep their meanings; the two report-related
record tags are additive in application 0.5.0.

## Comparing local runs

```bash
uv run aioproxy compare .local/runs/run-A .local/runs/run-B .local/runs/run-C > .local/comparison.json
uv run aioproxy compare .local/runs/run-A .local/runs/run-B --strict
```

`aioproxycheck.comparison.compare_runs(run_directories, strict=False)` and the
`compare` CLI consume two or more distinct run IDs in the supplied order. They
read validated journal prefixes without fetching sources or changing input files.
The additive schema-v1 `comparison_report` on stdout contains exact union and
intersection inventories, numerically ordered per-address run membership and a
histogram of addresses observed in exactly 1 through N runs. All i<j pairs use
run i as baseline: `intersection`, `additions` (j minus i) and
`not_observed_again` (i minus j). Each set includes canonical addresses, inclusive
ranges and exact CIDRs, separated by family. These set exports count unique
addresses; actual observation/attempt counts remain in each run's summary.

`cumulative` gives newly observed sets against all preceding supplied runs and
the growing union count. Order is explicit, not inferred chronology. Descriptive
`covering_networks` give per-run, union and intersection counts, with configurable
`--ipv4-prefix` (default 24) and `--ipv6-prefix` (default 64). Redirect stdout to
save all exact deltas; for example, `pairwise[0].additions.ipv4.exact_cidrs` is
the first pair's exact IPv4 addition export. No extra files are written.

Compatibility metadata separates configured gateway membership, credential/account,
pool configuration, raw input, sampling/transport settings, software, engine and
schema fingerprints/versions. Input changes can reflect formatting or source
changes even when gateway membership is identical. Egress set differences can
reflect sampling variation: **not observed again never means provider removal**.
Configured gateways, covering groups and observations do not establish complete
provider inventory. Even matching experiments do not prove independent assignments.

Exploratory comparison exits 0 with visible differences, partial-run dispositions,
journal issues and limitations. `--strict` rejects mismatched/unknown provenance
or incomplete runs with status 2 and structured compatibility evidence on stderr.
Invalid arguments, repeated run IDs and invalid prefixes exit 2; unreadable or
unsupported-schema journals exit 1 in both modes. Only validated supported schema
records are compared; exploratory mode never guesses a schema migration. A resumed
child contributes only its own journal; supply its parent explicitly to include it.
Memory grows with unique addresses and exported pairwise sets, so output can grow
quadratically with the number of runs. No provider membership change is inferred.

## Usage

Proxy list files are loaded from the `proxy/` directory. For example, this command reads `proxy/my_proxies.txt`:

```bash
uv run python check_proxies.py my_proxies.txt
```

Use `--proxy-type` only as a fallback for entries without an explicit scheme. Lines that already start with `http://`, `https://`, `socks4://`, or `socks5://` keep their own scheme.

```bash
uv run python check_proxies.py my_proxies.txt --proxy-type socks5
uv run python check_proxies.py proxy.enabled.socks5.kuvalda.msk.txt
```

Run several check rounds:

```bash
uv run python check_proxies.py my_proxies.txt --iterations 3
```

Use a custom IP detection endpoint. The response may be plain text IP or JSON with `ip`, `origin`, or `query`.

```bash
uv run python check_proxies.py my_proxies.txt --check-url https://api.myip.com
uv run python check_proxies.py my_proxies.txt --check-url "https://api.ipify.org?format=json"
```

Tune concurrency and transient error retries:

```bash
uv run python check_proxies.py my_proxies.txt --max-concurrency 200 --retries 1 --retry-backoff 0.2
```

### Optional geolocation after measurement

`discover`, `report` and `compare` never call a geo API. Enrich a journal
explicitly after its measurement has finished:

```bash
aioproxy enrich .local/runs/run-example --geo-cache-file geo_ip_cache.json \
  --geo-max-concurrency 20 --geo-rps 5 --geo-retries 3 \
  --geo-cache-ttl 2592000 --geo-negative-ttl 60
```

This command makes optional HTTPS requests to `ipwho.is` for canonical unique
IPv4/IPv6 egress addresses from the journal's validated prefix. It prints a
schema-v1 `geo_report` with countries (`N/A` on lookup failure), lookup/cache
failure counts and journal issues. It does not change the journal, manifest,
proxy success or request accounting. Interrupted history stays visibly partial.
Geo requests have their own concurrency/RPS/retry limits and a five-second
per-attempt timeout; they are outside the completed discovery's request budget.
All retries consume the geo rate limit. HTTP 429/5xx and transient errors can be
retried; numeric Retry-After delays are capped at 60 seconds. TLS verification
is enabled, environment proxies are ignored and redirects are disabled.

The shared `GeoEnricher` API deduplicates concurrent lookups by canonical IP;
`enrich(iterable)` bounds worker tasks independently of the proxy pool size.
Both legacy checker scripts also enrich only after **all** proxy iterations.
The detailed checker still includes countries in its final file; per-iteration
logs show the egress immediately. The simple checker prints an `IP: ... (CC)`
list after all iterations instead of inline countries on each result. Geo API
failures leave successful proxy results intact. Slow geo can delay final
country output, but cannot delay another scheduled proxy sweep.

The cache is now a schema-v1 `geo_cache` JSON snapshot containing positive
`entries` (`ip`, `country`, UTC `looked_up_at`) and separate transient `negative`
entries (`ip`, UTC `looked_up_at`). Positive TTL defaults to 30 days; transient
negative TTL defaults to 60 seconds. A zero TTL disables reuse for that class.
A failed refresh preserves the old positive entry and its original timestamp,
returns `N/A`, and can briefly suppress retries using the negative TTL. Future
or missing timestamps are stale. No provider error text is persisted.

Legacy IP-to-country dictionaries and concatenated/append-only JSON records
are read without manual conversion. Their lookup age remains unknown until
refreshed; old `N/A` values do not become permanent negatives. A successful
update atomically migrates all valid old entries into the new snapshot,
preserving unknown timestamps for entries not refreshed. Each completed lookup
saves a flushed snapshot via an atomic replacement, so interruption retains
completed updates or the preceding valid snapshot. Use one writer per cache
file. Truncated, invalid or unknown-schema files report issues, retain the
readable prefix in memory and are never silently overwritten; select a new
cache path or repair the file explicitly. Cache write failures are reported
separately and do not invalidate an egress observation. The simple legacy
checker uses only an in-memory cache.

Geolocation is enabled by default in legacy checkers. Disable it when country codes are not needed:

```bash
uv run python check_proxies.py my_proxies.txt --no-resolve-location
```

Tune geolocation lookups and cache:

```bash
uv run python check_proxies.py my_proxies.txt \
  --resolve-location \
  --geo-max-concurrency 20 \
  --geo-retries 3 \
  --geo-retry-backoff 1 \
  --geo-rps 5 \
  --geo-cache-file geo_ip_cache.json
```

Run extra checks for working proxies against domains from `domains.json`:

```bash
uv run python check_proxies.py my_proxies.txt --check-domains 10
uv run python check_proxies.py my_proxies.txt --check-domains all
uv run python check_proxies.py my_proxies.txt \
  --check-domains 20 \
  --domains-file domains.json \
  --domain-seed 123 --domain-expected-status 200 --domain-contains "Welcome" \
  --domain-results-file domain_check_results.jsonl
```

Domain inputs can be bare hosts, hosts with ports/paths, or full HTTP(S) URLs.
Bare hosts use HTTPS; explicit scheme, port, path, percent escapes and query are
preserved. Hostnames normalize to lowercase IDNA. Credentials, fragments, invalid
ports and malformed targets are rejected before the egress checks begin. HTTPS
failures never trigger an automatic HTTP downgrade. Redirects, environment proxy
routing and hidden retries remain disabled; TLS verification is required.

Domain success defaults to a 2xx HTTP status. `--domain-expected-status` can be
repeated to replace that set, and `--domain-contains` additionally requires a UTF-8
substring in the bounded response body. A 403/407/429 fails the default criteria.
`connection_reachable`, `tls_verified`, `status_code`, `expected_response` and
`status` are separate facts: receiving HTTP 403 confirms an HTTP response path but does not
pass content criteria or prove the target generated it. HTTP proxy responses
can originate at the gateway; verified target TLS provides stronger attribution. A 407 is proxy authentication evidence and does not prove
the target was reached. Unknown reachability/TLS/content facts are JSON null;
HTTP has no target TLS verification. Without a substring criterion, only the
status is evaluated; no claim about page content is made.

Domain checks use a fixed worker count and generate proxy/target pairs lazily.
The output is an exclusively created JSONL journal; choose a new filename for each
run. It starts with `record_type: domain_run`, then has `domain_start` intents and
`domain_result` records, and ends with `domain_terminal`. Each record is flushed
and fsynced before proceeding. Cancellation retains completed results and marks
in-flight outcomes unknown; a missing terminal, unmatched intent or truncated
last line means incomplete evidence. There is no automatic domain resume or tail
repair. These records have their own schema-v1 tags and never enter the egress
observation journal or change proxy/egress failure counts.

The run header records an automatically generated or supplied `--domain-seed`,
selection mode, selected opaque target IDs/origins, response criteria and transport
settings. Reproduce random selection with the same original ordered domain input,
count and seed. Actual paths, queries, response bodies and substring values stay
private; target IDs and substring hashes let you verify the same original input.
Keep the source file for replay. Seeds reproduce selection, not provider routing
or concurrent completion order. Public result URLs contain only the origin.

Migration: consumers of the older untagged JSONL should now filter for
`record_type == "domain_result"`; the package `run_domain_checks()` returns
counters instead of retaining a result list. Existing journals are never replaced.
Application 0.5.0 includes these changes; the existing egress/history schema is unchanged.

## Options

- `--proxy-type`, `-t`: fallback proxy type for scheme-less lines: `http`, `socks4`, or `socks5`. Default: `http`.
- `--iterations`, `-i`: number of check rounds. Default: `1`.
- `--resolve-location` / `--no-resolve-location`: write country code near each detected IP. Default: enabled.
- `--check-url`: endpoint used to detect proxy egress IP. Default: `https://api.myip.com`.
- `--max-concurrency`: maximum simultaneous proxy checks. Default: `200`.
- `--retries`: additional retry attempts per proxy. Default: `1`.
- `--retry-backoff`: base retry delay in seconds. Default: `0.2`.
- `--geo-max-concurrency`: maximum simultaneous geolocation lookups. Default: `20`.
- `--geo-retries`: additional retry attempts for geolocation requests. Default: `3`.
- `--geo-retry-backoff`: base geolocation retry delay in seconds. Default: `1.0`.
- `--geo-rps`: geolocation requests per second; `0` disables throttling. Default: `5.0`.
- `--geo-cache-file`: atomic schema-v1 geolocation cache file. Default: `geo_ip_cache.json`.
- `--geo-cache-ttl`: positive cache TTL in seconds. Default: `2592000` (30 days).
- `--geo-negative-ttl`: transient negative cache TTL in seconds. Default: `60`; `0` disables reuse.
- `--check-domains`: after the main proxy check, test working proxies against `N` random domains or `all` domains from the domains file.
- `--domains-file`: JSON file for domain checks. Default: `domains.json`.
- `--domain-results-file`: new, exclusive JSONL journal path. Default: `domain_check_results.jsonl`.
- `--domain-seed`: integer seed for reproducible random target selection.
- `--domain-expected-status`: accepted HTTP status (repeatable); default: 2xx.
- `--domain-contains`: required UTF-8 response substring; default: status-only evaluation.

## Proxy Line Formats

Supported by `check_proxies.py` and `aioproxy_check.py`:

- `http://host:port`
- `http://login:pass@host:port`
- `socks4://host:port`
- `socks5://host:port`
- `host:port`
- `host:port:login:pass`
- `login:pass:host:port`
- `login:pass@host:port`
- `host:port@login:pass`
- `socks5://host:port:login:pass`
- `socks4://host:port:login:pass`

Scheme-less entries use `--proxy-type`. Normalization validates the endpoint,
lowercases DNS names and schemes, canonicalizes IP addresses and ports, and is
idempotent. IPv6 gateways require brackets, for example
`http://demo:synthetic@[2001:db8::1]:8080`. No DNS lookup or connectivity test
occurs during parsing.

Credentials are decoded once from percent escapes and then URL-encoded. Use
`username:password@host:port` with percent escapes for delimiters in credentials:
`demo%3Aname:p%40ss%3Aword%25@proxy.example.com:8080`. A literal percent must be
written as `%25`; malformed escapes, empty usernames and control characters are
rejected. Empty passwords are supported. Legacy colon formats retain two
credential fields; use the canonical `@` form for embedded colons or ambiguous
host/port-like credentials. In colon formats a dotted hostname, `localhost` or
bracketed IPv6 in the first position selects host-first input, otherwise the
same hint in the third position selects credentials-first input; with neither,
host-first takes precedence. In `@` formats a valid right-hand endpoint or a
recognizable right-hand host selects canonical input, including when its port
is invalid. Use canonical input for ambiguous reverse formats.

`socks5h://` is preserved and parsed as SOCKS5 with remote target DNS;
`socks5://` expresses local target DNS. HTTP(S) target DNS is delegated to the
proxy. The shared transport enforces this DNS policy. IPv6 scope identifiers, URL paths, queries and fragments
on the gateway are unsupported.

Empty lines, `#` comments and rows containing only recognized column names
(including `host` and `port`) are skipped. Migration from permissive parsing:
invalid lines now raise `ProxyParseError` rather than becoming malformed proxy
URLs or being counted as network failures. Errors contain a code and, when
loading a file, its 1-based line number, without echoing credentials.
`parse_proxy()` returns a structured valid/skipped/invalid result;
`load_proxy_file_detailed()` retains every line's status and `duplicate_of`
reference to the first equivalent line. Duplicate URLs stay in input order and
in the returned proxy list. The legacy `load_proxy_file()` return value remains
`(proxy_urls, skipped_line_count)` for valid files and raises on invalid input.

## Output Files

`check_proxies.py` writes these files in the current working directory:

- `ok_proxies_with_ip.txt`: working proxies with all observed egress IPs and country codes when geolocation is enabled.
- `ok_proxies.txt`: public identities of working proxies only (not reusable connection URLs).
- `bad_proxies.txt`: proxies that never succeeded, with fail count, last error, and last check time.
- `actions.log`: detailed run log.
- `geo_ip_cache.json`: timestamped atomic IP-to-country/negative cache when geolocation is enabled.
- `domain_check_results.jsonl`: tagged domain run/intents/results/terminal journal when `--check-domains` is used.

## CLI safety and exit status

Importing any checker module or running any entry script with `--help` does not
configure logging, create/truncate `actions.log`, read input lists or run checks.
The main CLI initializes its log only after validating configuration and inputs.

All three scripts return `0` for a completed run or help, `2` for invalid
arguments/configuration/input, `1` for startup or execution failure, and `130` for
keyboard interruption. A completed run can contain failed probes, including all
probes failing; exit status describes execution, not proxy health. Invalid input
and domain configuration fail before measurements and cannot produce a successful
final summary. Failures while writing output return nonzero and may leave partial
files; existing output from an earlier run is not evidence of this run's success.

Migration: console output, normal text reports, helper result dictionaries and
JSON Lines now use `proxy-<16 hex digits> scheme://host:port`. The ID hashes the
canonical private connection URL, so distinct credentials remain distinct public
identities. These IDs describe gateways, not observed egress IPs. URL origins in
diagnostics omit userinfo, paths, queries and fragments. External exception text,
headers and response reason phrases are replaced by safe error types/HTTP codes.

Normal reports no longer contain reusable authenticated proxy URLs. To export
working connection URLs explicitly, choose a new private, ignored path:

```bash
uv run python check_proxies.py my_proxies.txt --export-credentials .local/working-proxies.txt
```

The parent directory must exist. The export is created exclusively with mode
`0600`; an existing destination is never overwritten. This is the only output
intended to contain proxy credentials. Keep it private and out of Git. Consumers
of old `ok_proxies.txt` connection lists should migrate to this explicit export.

## Result

Example console output (illustrative public IDs):

```text
Loaded 4 proxies from pool pool-default (default_type_for_scheme_less=http)
Check URL: https://api.myip.com
Concurrency=200, retries=1, retry_backoff=0.2s
Geo settings: concurrency=20, retries=3, retry_backoff=1.0s, rps=5.0, cache=geo_ip_cache.json
Skipped 1 non-proxy lines (headers/comments/empty).
Iteration 1: 100%|##########| 4/4 [00:02<00:00,  1.80it/s]
OK: proxy-0123456789abcdef http://proxy-a.example:8080 -> IP: 203.0.113.10
OK: proxy-123456789abcdef0 socks5://proxy-b.example:1080 -> IP: 198.51.100.25
BAD: proxy-23456789abcdef01 http://proxy-c.example:3128 -> TimeoutError
BAD: proxy-3456789abcdef012 http://proxy-d.example:8080 -> ClientResponseError
Iteration 1 summary: OK: 2 (50%) / BAD: 2 (50%)
Geo enrichment: lookup_failures=0, cache_issues=0, cache_write_failures=0
==================================================
FINAL SUMMARY for 1 iterations:
Total checks: 4
Total OK: 2
Total BAD: 2
Success rate: 50%
Working proxies with IPs saved to ok_proxies_with_ip.txt
Working proxies only saved to ok_proxies.txt
Never-successful proxies saved to bad_proxies.txt
==================================================
```

Example `ok_proxies_with_ip.txt`:

```text
proxy-0123456789abcdef http://proxy-a.example:8080 -> 203.0.113.10 (US)
proxy-123456789abcdef0 socks5://proxy-b.example:1080 -> 198.51.100.25 (DE)
```

Example `bad_proxies.txt`:

```text
proxy-23456789abcdef01 http://proxy-c.example:3128 | Fails: 1 | Last error: TimeoutError | Last check: 2026-05-08 23:15:00
proxy-3456789abcdef012 http://proxy-d.example:8080 | Fails: 1 | Last error: ClientResponseError | Last check: 2026-05-08 23:15:01
```

Example domain result fields from `domain_check_results.jsonl` (identities and timing omitted):

```json
{"schema_version": 1, "record_type": "domain_result", "endpoint_id": "endpoint-0123456789abcdef", "connection_reachable": true, "tls_verified": true, "message": "HTTP 403", "status": false, "status_code": 403, "expected_response": false, "error_stage": "http", "url": "https://example.com"}
```

## Legacy Scripts

`aioproxy_check.py` is a simpler checker that prints aggregate results and supports `--proxy-type`, `--iterations`, `--resolve-location` / `--no-resolve-location`, and `--check-url`.

```bash
uv run python aioproxy_check.py my_proxies.txt
uv run python aioproxy_check.py my_proxies.txt --proxy-type socks4
uv run python aioproxy_check.py my_proxies.txt --iterations 3 --no-resolve-location
```

`aioproxy_check_forwarded.py` repeatedly checks a forwarded proxy supplied with
`--proxy` or the `AIOPROXY_FORWARDED_PROXY` environment variable. The no-argument
invocation remains supported when that environment variable is configured; an
unset variable now fails with exit `2` rather than checking a placeholder.
`--requests` defaults to `500`. All legacy filename-based invocations above remain
supported. Importing either legacy module is harmless.

```bash
uv run python aioproxy_check_forwarded.py  # configured environment variable
uv run python aioproxy_check_forwarded.py --proxy http://proxy.example.com:8080 --requests 3
```

## Tests

```bash
uv run python -m unittest discover -s tests
```

The CI/release path runs the suite under a loopback-only Python socket guard:

```bash
rtk proxy env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B scripts/offline_suite.py
rtk proxy python3 -B scripts/release_check.py --python 3.12 --evidence .local/release-evidence.json
```

The release check uses a fresh locked environment, builds and installs both
distributions, audits archive contents/credential patterns and runs installed
CLI smoke and end-to-end acceptance. Add `--offline` when setup/build dependencies
are cached. CI targets CPython 3.12–3.14 and uploads aggregate evidence only.

## Donates

[![Buy Me a Coffee](https://www.buymeacoffee.com/assets/img/custom_images/orange_img.png)](https://www.buymeacoffee.com/osintech)

## Development and agent workflow

See [project instructions](AGENTS.md), [contributing](CONTRIBUTING.md),
[versioning](VERSIONING.md), [changelog](CHANGELOG.md),
[implementation plan](docs/implementation-plan.md),
[task specification](docs/backlog.json), and [Paperclip operations](docs/paperclip.md).
See [TODO](TODO.md) for current work and [euvds acceptance](docs/euvds-acceptance.md) for verified results.

## Importing historical curl journals

`aioproxy import-curl` reads caller-supplied local JSONL without modifying the
original. It creates an exclusive run directory under the chosen history root:

```bash
uv run aioproxy import-curl /private/input/journal.jsonl --history-root .local/imports
uv run aioproxy report .local/imports/legacy-EXAMPLE
uv run aioproxy compare .local/imports/legacy-A .local/imports/legacy-B
```

Each original line must end in a newline and contain exactly `row`, `iteration`,
`endpoint`, `gateway`, `time_utc`, `duration`, `curl_code`, `http_status`, `ip` and
`error`. Row and iteration are positive integers; time is an explicit UTC ISO
string or null; duration is finite nonnegative seconds or null. Curl code is an
integer; HTTP status is a three-digit string (`000` means no recorded status).
IP/error may be null. A recorded IP must be valid and consistent with curl zero
and a 2xx response. Equivalent IP spellings canonicalize. Missing IP with a
nonzero curl code or HTTP error is a failed attempt; other missing outcomes
remain unknown. Malformed rows, contradictory fields, unsupported fields,
oversized lines and truncated tails fail the import rather than silently
skipping evidence. A failed import can leave partial output without a committed
manifest; keep it for local inspection and use a fresh import directory.

The additive schema-v1 `legacy_curl_manifest` and `legacy_curl_row` tags are
separate from modern history contracts. The manifest stores the exact original
SHA-256, imported journal SHA-256, row count, import UTC time and importer version.
It identifies the historical engine as curl, with engine version unknown.
Original paths are omitted. Rows preserve original row/iteration, UTC time,
duration, curl code, HTTP status and canonical IP. Public endpoint origins remain
visible; original endpoint/gateway/error strings are represented by SHA-256
fingerprints. Private URL paths, queries, credentials, gateway/account strings
and external error text are omitted. Keep original files privately for raw
forensics; hashes do not recover them.

Reports validate the imported schema, sequence, journal hash and row count before
using evidence. They work after the original file has moved or disappeared.
Known UTC values are retained, with timestamp phase and duration clock provenance
explicitly unknown. Historical protocol, HTTP/engine version, DNS, IP-family
policy, connection reuse, TLS policy, retries, timeouts, concurrency, sampling,
pool membership and run completion remain unknown. Rows count actual attempts;
logical probe/retry grouping is unknown. Successfully reading a complete file
does not establish that the historical experiment completed. The legacy summary
therefore uses `disposition: unknown` and `logical_probes: null`; it does not
change the modern `RunSummary` contract. Strict comparison rejects these unknown
experiments; exploratory comparison preserves the metadata and exact set deltas.
Imports cannot resume network discovery. Observations never establish provider
removal, independent assignments or full pool completeness.

For the separately authorized three-journal historical acceptance, supply three
private files in run order and a private output root:

```bash
rtk proxy env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B scripts/accept_legacy_import.py \
  /private/input/first.jsonl /private/input/second.jsonl /private/input/third.jsonl \
  --output-root .local/historical-acceptance
```

The offline procedure prints aggregate evidence only: 70,012 rows per journal,
unique counts 618/599/578, prior union 636, union 639, intersection 526 and exactly
3 newly observed addresses in run three. It checks original hashes before/after,
recorded fingerprints and unknown metadata. Originals and imported real address
artifacts stay private and outside Git. Public tests use only the synthetic
fixture under `tests/fixtures/`; temporary private paths are never a runtime or
CI requirement. Application 0.5.0 includes this importer; existing modern schema-v1 meanings are unchanged.

## Rights and reuse

The software is distributed under the [MIT License](LICENSE). Keep the copyright and permission notices with redistributed copies.
