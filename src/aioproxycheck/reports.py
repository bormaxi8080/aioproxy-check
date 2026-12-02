"""Read-only inventory reports derived from validated journal prefixes."""

from pathlib import Path
import json

from .analysis import DeclaredInventory, InventoryBuilder, declared_coverage
from .contracts import _require
from .history import HistoryError, RunManifest, rebuild_summary


def inventory_report(run_directory, *, declarations=(), ipv4_prefix=24, ipv6_prefix=64):
    """Return a JSON-ready schema-v1 report, retaining incomplete-run evidence.

    Does not read cached summaries, modify journals, fetch declared sources or
    make network requests. A continuation reports only its own journal; parent
    evidence must be supplied explicitly to future multi-run comparisons.
    """
    try:
        kind = json.loads((Path(run_directory) / "manifest.json").read_text(encoding="utf-8")).get("record_type")
    except (OSError, ValueError, AttributeError, UnicodeError):
        raise HistoryError("Cannot read inventory provenance.") from None
    if kind == "legacy_curl_manifest":
        from .legacy_import import legacy_report

        _require(not declarations)
        return legacy_report(run_directory, ipv4_prefix=ipv4_prefix, ipv6_prefix=ipv6_prefix)
    builder = InventoryBuilder()
    rebuilt = rebuild_summary(run_directory, observation_sink=builder.add)
    try:
        manifest = RunManifest.from_json((Path(run_directory) / "manifest.json").read_text(encoding="utf-8"))
        _require(manifest.run_id == rebuilt.summary.run_id)
    except (OSError, ValueError, TypeError, UnicodeError):
        raise HistoryError("Cannot read inventory provenance.") from None
    declarations = tuple(declarations)
    _require(all(type(d) is DeclaredInventory and d.pool_id == manifest.pool.pool_id for d in declarations))

    def iso(when):
        return when.isoformat().replace("+00:00", "Z") if when is not None else None

    return {
        "schema_version": 1, "record_type": "inventory_report",
        "summary": rebuilt.summary.to_dict(),
        "journal_issues": list(rebuilt.issues), "valid_records": rebuilt.valid_records,
        "provenance": {"run_id": manifest.run_id, "pool_id": manifest.pool.pool_id,
                       "input_fingerprint": manifest.input_fingerprint,
                       "settings_fingerprint": manifest.settings_fingerprint,
                       "software_version": manifest.software_version,
                       "engine": manifest.config.engine, "engine_version": manifest.config.engine_version,
                       "manifest_schema_version": manifest.schema_version,
                       "config_schema_version": manifest.config.schema_version,
                       "membership_fingerprint": manifest.pool.membership_fingerprint,
                       "credential_fingerprint": manifest.pool.credential_fingerprint,
                       "configuration_fingerprint": manifest.pool.configuration_fingerprint,
                       "started_at": iso(manifest.started_at),
                       "parent_run_id": manifest.resume.parent_run_id if manifest.resume else None},
        "observation_times": {"first_observed_at": iso(builder.first), "last_observed_at": iso(builder.last),
                              "unknown_timestamp_count": builder.unknown_times},
        "observed": builder.inventory(ipv4_prefix=ipv4_prefix, ipv6_prefix=ipv6_prefix),
        "declared_inventories": [declared_coverage(builder, d) for d in declarations],
        "limitations": ["Observed addresses describe this journal's validated prefix only.",
                        "Covering networks and declared allocations do not prove pool membership or completeness.",
                        "Repeated observations do not establish independent IP assignments."],
    }


def main(argv):
    import argparse
    import json
    import sys

    class Parser(argparse.ArgumentParser):
        def error(self, message):
            self.exit(2, "Configuration error: invalid report arguments.\n")

    parser = Parser(prog="aioproxy report", description="Offline exact observed inventory as JSON on stdout.")
    parser.add_argument("run_directory")
    parser.add_argument("--ipv4-prefix", type=int, default=24, help="Descriptive covering group prefix (default 24)")
    parser.add_argument("--ipv6-prefix", type=int, default=64, help="Descriptive covering group prefix (default 64)")
    parser.add_argument("--declared-inventory", action="append", default=[], help="Local dated declaration JSON; repeatable")
    args = parser.parse_args(argv)
    try:
        declarations = tuple(DeclaredInventory.from_json(Path(path).read_text(encoding="utf-8"))
                             for path in args.declared_inventory)
        result = inventory_report(args.run_directory, declarations=declarations,
                                  ipv4_prefix=args.ipv4_prefix, ipv6_prefix=args.ipv6_prefix)
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        return 0
    except HistoryError:
        print("Cannot read run history for report.", file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, UnicodeError):
        print("Configuration error: invalid inventory input or settings.", file=sys.stderr)
        return 2
