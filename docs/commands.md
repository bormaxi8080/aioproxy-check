# Command guide

Install with Python 3.12+ and `uv sync --locked`. `aioproxy --version` reports the
installed application version. `python -m aioproxycheck` uses the same dispatcher.
Run each command with `--help` for its actual options. Help/imports create no
outputs or network requests. Commands below are configuration examples; live
checks need authorization for the specific pool, endpoints and budget.

| Operation | Command | Network and outputs |
| --- | --- | --- |
| Basic check | `aioproxy pool.txt --no-resolve-location` | Proxy-routed requests; legacy text reports/log |
| Inspect input | `aioproxy pool.txt --inspect-input` | Local input only; safe snapshot on stdout |
| Discovery preview | `aioproxy discover pool.txt --endpoint https://echo.example.com/ip --max-requests 20 --rounds 2 --plan` | No requests or files |
| Discovery | Same command without `--plan` | Bounded actual requests; exclusive `.local/runs/run-...` journal |
| Inventory | `aioproxy report .local/runs/run-A` | Offline; exact inventory JSON on stdout |
| Comparison | `aioproxy compare .local/runs/run-A .local/runs/run-B .local/runs/run-C` | Offline; ordered exploratory comparison JSON |
| Strict comparison | Same comparison with `--strict` | Reject differing, unknown or incomplete provenance |
| Geo enrichment | `aioproxy enrich .local/runs/run-A --geo-cache-file .local/geo.json` | Separate geo requests on cache misses/expiry; never edits egress history |
| Historical import | `aioproxy import-curl /private/input/run.jsonl --history-root .local/imports` | Offline; exclusive imported journal |

There is no `check` subcommand: basic checking retains the positional input
syntax. `check_proxies.py` is a compatibility wrapper for it. The simpler
`aioproxy_check.py` and forwarded `aioproxy_check_forwarded.py` remain source
checkout entry points; their options differ and they do not produce discovery
journals. Prefer `discover` when durable incremental attempt evidence is needed.

For discovery, use explicit `--endpoint` arguments (repeatable),
`--endpoint-strategy alternate|verify` and `--max-requests`. Verify queries every
service; differing valid IPs stay recorded. Retries, pilots, secondary services
and unknown reservations all consume the actual-request budget. Repeat profiles
use `--rounds`; timed profiles use `--duration` plus periodic full sweeps, with
optional sentinels. Configure timeouts, concurrency, RPS and expected rotation
explicitly for the authorized experiment. Geolocation/domain checks do not run
inside this scheduler. See README for sampling and stopping semantics.

After interruption, retain the original private inputs/options and add
`--resume .local/runs/run-A --plan`. Preview validates compatibility and remaining
budget without claiming a continuation. Remove `--plan` to create the child run.
Keep the parent and child: each report reads its own journal. Supply both to
comparison when their combined observations matter. Do not sum unique counts;
use exact union. SIGINT exits 130 and SIGTERM 143 after durable writes drain.

Reports expose canonical IPv4/IPv6 addresses, exact inclusive ranges/CIDRs,
observation counts and UTC bounds. Covering groups are descriptive. Comparison
follows caller-supplied order, producing union/intersection, all pairwise deltas,
cumulative discoveries and compatibility facts. A missing observation means
“not observed again”, never “removed”. Redirect stdout to a new private output
path when saving observed inventories; do not add real journals to Git.

Basic-check geo defaults on; `--no-resolve-location` avoids it. Domain checks are
explicit via `--check-domains N|all --domains-file FILE`, optionally seeded and
with accepted status/content criteria. Choose a fresh `--domain-results-file`.
These diagnostics are separate from discovery history. Post-run enrichment uses
fresh positive cache entries, but may contact the geo service for other IPs;
there is no cache-only CLI flag. Authorize that separate geo budget before use.

See [migration and release limits](release-readiness.md), and README for parser,
source, domain, cache, credential-export and historical-import details.
