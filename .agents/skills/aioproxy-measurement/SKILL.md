---
name: aioproxy-measurement
description: Implement or review aioproxy-check probe scheduling, attempt journals, egress inventories, exact CIDR exports, run comparison or legacy measurement imports.
---

# Measurement development

Read repository `AGENTS.md` and the assigned `docs/backlog.json` task. Keep the
shared contracts in `docs/implementation-plan.md` intact across runner, history
and analysis changes.

Model gateway/egress/provider inventory separately. Preserve every actual retry
attempt and its endpoint, UTC time, monotonic duration and error stage. Store
only credential-safe identities in normal artifacts. Explicitly record DNS,
IP family, connection policy, engine and sampling settings.

Time rotation needs distinct observation windows; repeated fresh connections
inside one window are not independent assignments. Sentinels supplement full
sweeps. Apply budget/minimum-window stop rules without claiming complete pool
coverage. Multiple echo services may legitimately return different IPs under
request rotation; retain evidence rather than requiring false equality.

Canonicalize IP values, separate address families and validate exact CIDRs by
set equivalence. Preserve observed boundary addresses. Covering networks and
ASN allocations are descriptive only. Compare not-observed-again separately
from authoritative removal. Incompatible manifests and interrupted runs must
remain visible in comparison output.

Validate with synthetic protocols/addresses, virtual clocks and interruption
cases. Do not start live network probes unless authorized by the current issue
or existing session. For AP-11, import operator-supplied historical journals
without editing originals or inventing missing metadata; expected aggregate
counts are documented in the plan. Never bake their temporary paths into runtime.
