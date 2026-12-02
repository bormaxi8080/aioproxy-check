# 0.5.0 local release readiness

AP-14 / AIO-15 closes the sequential modernization batch at application 0.5.0.
This is a local readiness record dated 2026-12-03, not a published release.
The application version, lockfile and README agree. Runtime dependency versions
are unchanged. Existing schema-v1 record meanings remain unchanged; newer tagged
records and optional manifest fields require current readers.

## Reproduce validation

Python requires 3.12 or later. The CI matrix is CPython 3.12, 3.13 and 3.14 on
Linux; local results and exact patch versions are recorded in evidence. Windows
is not validated: resume uses POSIX advisory locks and signal handling.
`uv` and the build backend are pinned to 0.13.12. Direct runtime dependencies
remain aiohttp 3.13.5, aiohttp-socks 0.10.1, certifi 2026.2.25, colorama 0.4.6
and tqdm 4.67.3. All transitive versions/hashes remain in `uv.lock`.

```bash
rtk proxy python3 -B scripts/release_check.py --python 3.12 \
  --evidence .local/release-evidence.json
# With all interpreter/dependency/build inputs cached:
rtk proxy python3 -B scripts/release_check.py --python 3.12 --offline \
  --evidence .local/release-evidence-offline.json
```

Each execution creates a fresh private temporary environment, performs `uv sync --locked
--no-editable`, runs the full suite, builds wheel/sdist, audits their members and
credential patterns, installs each artifact and checks dependency consistency,
module/console version/help and the installed CLI end-to-end scenario. Tests
inherit a loopback-only Python socket/DNS guard, including ordinary CLI child
processes. The guard is regression protection, not an OS network sandbox. Tests
that install their own stricter guard retain it. Setup/build may download locked
packages unless `--offline` is specified; tests never need public proxy, echo,
provider or geo services. Ephemeral TLS certificates use local `openssl`.

The end-to-end scenario verifies two synthetic echo origins through a loopback
stand-in that never opens upstream sockets. It checks rotating documentation IPs,
a real SIGINT with one committed success and one unknown outcome, unchanged
parent evidence, read-only resume preview, cumulative six-request reservation
budget, distinct continuation and a third run. Twelve total admitted calls across
three journals produce union four, intersection zero and one new address in the
third run. Reports preserve incompleteness, strict comparison rejects it and
exact CIDRs expand to precisely the observed set. Credential/path/query canaries
never enter public journals or reports. Existing tests also cover SIGTERM, TLS,
HTTP/SOCKS routing, timed schedules, retries, importer, geo and domain behavior.

Evidence JSON records the exact checked Git commit, whether the working tree was
clean, installed interpreter/dependency versions, distribution SHA-256 values and
passed check groups. A dirty-tree run is preparatory evidence only. Final evidence
must name the committed clean revision and is attached to AIO-15 after commit;
the issue completion report links every task/commit. CI uploads only this
aggregate JSON, never run directories, credentials, journals or proxy inputs.
Archive allowlists and common token/userinfo checks reduce accidental disclosure;
they cannot prove that arbitrary unknown secret strings are absent.

## Migration from 0.1.0

Use the installed `aioproxy` command or `python -m aioproxycheck`. The basic check
is still positional (`aioproxy pool.txt`), with the legacy file wrappers available
in a source checkout. See the [command guide](commands.md).

- Parsing now rejects invalid/ambiguous inputs with a safe diagnostic instead of
  treating them as network failures. Percent escapes decode once; encode literal
  `%` as `%25`, bracket IPv6 gateways and use canonical userinfo for delimiters.
- Ordinary reports contain opaque gateway identities, never reusable credentials.
  Consumers of old `ok_proxies.txt` connection lists must opt into
  `--export-credentials` at a fresh private ignored path. The export is exclusive
  and mode 0600. Gateway identities are distinct from observed egress addresses.
- Legacy text outputs remain separate from discovery's tagged schema-v1 journals.
  Read tagged records by `record_type` and `schema_version`, retain unknown facts
  as null and preserve original journals. Cached summaries can be rebuilt.
- Domain JSONL uses `domain_run`, `domain_start`, `domain_result` and
  `domain_terminal`. Filter result consumers for `domain_result`; the package
  function now returns counters. Use a fresh output path. Bare hosts use HTTPS;
  non-2xx statuses fail unless explicitly accepted. Content criteria are optional.
  Domain journals have no automatic resume or tail repair.
- Legacy geo dictionaries/concatenated JSON migrate to timestamped schema-v1
  caches. Unknown ages remain unknown. Damaged caches are protected from implicit
  replacement; choose a fresh cache or repair explicitly. Geo enrichment follows
  measurement and never changes successful egress evidence.
- Resume requires matching software/engine/settings/input fingerprints. Runs made
  under 0.1.0 cannot be resumed by 0.5.0; keep the original environment if resuming
  them is necessary. They remain readable by report/compare. Never edit manifests
  to bypass compatibility or remove a continuation claim to reuse a budget.
- Imported historical curl rows preserve attempts and UTC evidence; unknown
  settings, logical grouping and completion remain unknown. Strict comparison
  rejects unknown/incomplete experiments. Exploratory deltas are observed sets,
  never proof of provider removal or complete inventory.

## Batch evidence map

| Task | Deliverable | Local implementation commit |
| --- | --- | --- |
| AIO-2 / AP-01 | Canonical parser | `b84fa34` |
| AIO-3 / AP-02 | Safe CLI/imports | `cdd31e9` |
| AIO-4 / AP-03 | Package/contracts | `e85cfc3` |
| AIO-5 / AP-04 | Transport/accounting | `30a846e` |
| AIO-7 / AP-06 | Sources/provenance | `ee5b8f3` |
| AIO-6 / AP-05 | Durable history | `33765b7` |
| AIO-8 / AP-07 | Discovery scheduler | `1f51d21` |
| AIO-9 / AP-08 | Interruption/resume | `72a4fdf` |
| AIO-10 / AP-09 | Exact inventories | `abcfca4` |
| AIO-11 / AP-10 | Multi-run comparison | `894e520` |
| AIO-12 / AP-11 | Historical imports | `30c8537` |
| AIO-13 / AP-12 | Independent enrichment | `c4aa577` |
| AIO-14 / AP-13 | Streamed domain diagnostics | `00ce011` |
| AIO-15 / AP-14 | CI/release/offline acceptance | Exact final commit in issue/evidence JSON |

Historical acceptance in AIO-12 already validated the three private originals:
70,012 rows each; unique counts 618/599/578; prior union 636; union 639;
intersection 526; exactly three newly observed addresses in run three. Original
hashes remained unchanged. These aggregate results are prior task evidence;
AP-14 CI uses synthetic fixtures and never reads private reference journals.

## Delivery limits

No live provider behavior, pool completeness, independent assignment frequency
or public-service availability is established by offline checks. A fresh
connection does not imply an independent assignment under time rotation.
No push, merge, tag, package publication, deployment or credential change is part
of this readiness task. Hosted CI execution and repository protection settings
are not verified by local tests; they require authorized remote delivery.
