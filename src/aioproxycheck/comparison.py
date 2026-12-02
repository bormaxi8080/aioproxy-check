"""Offline comparisons of empirical sets in caller-supplied run order.

Every delta is an exact observed set. Configured gateway membership differences
are separate metadata and never evidence of provider egress additions/removals.
"""

from collections import Counter
from itertools import combinations
import ipaddress

from .analysis import observed_inventory
from .contracts import _require
from .history import HistoryError
from .reports import inventory_report


class CompatibilityError(ValueError):
    """Strict comparison rejected evidence; details are safe metadata only."""

    def __init__(self, compatibility):
        super().__init__("Runs are not strictly compatible.")
        self.compatibility = compatibility


def compare_runs(run_directories, *, strict=False, ipv4_prefix=24, ipv6_prefix=64):
    """Compare two or more validated journals without modifying input files.

    Order is explicit, not inferred from names or timestamps. All i<j pairs use
    i as baseline. Strict mode requires matching experiment provenance and
    completed journals; exploratory mode retains mismatches and interruptions.
    Unsupported journal schemas fail validation even in exploratory mode.
    """
    reports = [inventory_report(path, ipv4_prefix=ipv4_prefix, ipv6_prefix=ipv6_prefix)
               for path in run_directories]
    _require(len(reports) >= 2)
    ids = [r["provenance"]["run_id"] for r in reports]
    _require(len(set(ids)) == len(ids))
    sets = [{ipaddress.ip_address(ip) for family in ("ipv4", "ipv6")
             for ip in r["observed"][family]["addresses"]} for r in reports]

    def export(values):
        result = observed_inventory((str(ip) for ip in values), ipv4_prefix=ipv4_prefix,
                                    ipv6_prefix=ipv6_prefix)
        # These are derived sets, not counts of actual journal observations.
        del result["observation_count"]
        for family in ("ipv4", "ipv6"):
            del result[family]["observation_count"]
        return result

    fields = ("pool_id", "membership_fingerprint", "credential_fingerprint",
              "configuration_fingerprint", "input_fingerprint", "settings_fingerprint",
              "engine", "engine_version", "software_version", "manifest_schema_version",
              "config_schema_version")
    differences = []
    for i, j in combinations(range(len(reports)), 2):
        left, right = reports[i]["provenance"], reports[j]["provenance"]
        changed = [key for key in fields if left[key] != right[key]]
        unknown = [key for key in fields if left[key] is None or right[key] is None]
        if changed or unknown:
            differences.append({"baseline_run_id": ids[i], "run_id": ids[j],
                                "differing_fields": changed, "unknown_fields": unknown})
    incomplete = [ids[i] for i, r in enumerate(reports)
                  if r["summary"]["disposition"] != "completed" or r["journal_issues"]]
    compatibility = {"strict_compatible": not differences and not incomplete,
                     "differences": differences, "incomplete_run_ids": incomplete}
    if strict and not compatibility["strict_compatible"]:
        raise CompatibilityError(compatibility)

    union = set().union(*sets)
    intersection = set.intersection(*sets)
    pairwise = []
    for i, j in combinations(range(len(sets)), 2):
        pairwise.append({"baseline_run_id": ids[i], "run_id": ids[j],
                         "intersection": export(sets[i] & sets[j]),
                         "additions": export(sets[j] - sets[i]),
                         "not_observed_again": export(sets[i] - sets[j])})
    seen, cumulative = set(), []
    for run_id, values in zip(ids, sets):
        cumulative.append({"run_id": run_id, "newly_observed": export(values - seen),
                           "cumulative_unique_count": len(seen | values)})
        seen.update(values)
    members = {ip: [ids[i] for i, values in enumerate(sets) if ip in values] for ip in union}
    histogram = Counter(len(run_ids) for run_ids in members.values())
    networks = {}
    for ip, run_ids in members.items():
        prefix = ipv4_prefix if ip.version == 4 else ipv6_prefix
        network = ipaddress.ip_network((ip, prefix), strict=False)
        row = networks.setdefault(network, {"cidr": str(network), "union_count": 0,
            "intersection_count": 0, "run_counts": dict.fromkeys(ids, 0)})
        row["union_count"] += 1
        row["intersection_count"] += len(run_ids) == len(ids)
        for run_id in run_ids:
            row["run_counts"][run_id] += 1
    limitations = [
        "Not observed again does not mean removed from the provider pool.",
        "Egress set differences can reflect sampling variation; provider membership changes are not established.",
        "Membership fingerprints describe configured gateways, not provider egress inventory.",
        "Matching settings do not prove independent assignments or complete pool coverage.",
        "Each run contributes its validated journal prefix only; parent journals must be supplied explicitly.",
        "Cumulative discovery follows supplied run order, not inferred chronology.",
    ]
    if differences:
        limitations.append("Experiment provenance differs or is unknown; inspect compatibility differences.")
    if incomplete:
        limitations.append("Incomplete runs contribute partial observations and can bias all set comparisons.")
    return {
        "schema_version": 1, "record_type": "comparison_report",
        "mode": "strict" if strict else "exploratory", "run_order": ids,
        "compatibility": compatibility,
        "runs": [{"provenance": r["provenance"], "summary": r["summary"],
                  "journal_issues": r["journal_issues"], "valid_records": r["valid_records"],
                  "observation_times": r["observation_times"],
                  **({"historical": r["historical"], "limitations": r["limitations"]}
                     if "historical" in r else {})} for r in reports],
        "union": export(union), "intersection": export(intersection),
        "membership": [{"address": str(ip), "run_count": len(members[ip]), "run_ids": members[ip]}
                       for ip in sorted(union, key=lambda ip: (ip.version, int(ip)))],
        "membership_counts": [{"run_count": n, "address_count": histogram[n]}
                              for n in range(1, len(ids) + 1)],
        "pairwise": pairwise, "cumulative": cumulative,
        "covering_networks": {"proves_pool_membership": False,
            "ipv4_prefix": ipv4_prefix, "ipv6_prefix": ipv6_prefix,
            "networks": [networks[n] for n in sorted(networks,
                         key=lambda n: (n.version, int(n.network_address)))]},
        "limitations": limitations,
    }


def main(argv):
    import argparse
    import json
    import sys

    class Parser(argparse.ArgumentParser):
        def error(self, message):
            self.exit(2, "Configuration error: invalid compare arguments.\n")

    parser = Parser(prog="aioproxy compare", description="Offline observed-set comparison as JSON on stdout.")
    parser.add_argument("run_directories", nargs="+")
    parser.add_argument("--strict", action="store_true", help="Reject differing, unknown or incomplete experiments")
    parser.add_argument("--ipv4-prefix", type=int, default=24)
    parser.add_argument("--ipv6-prefix", type=int, default=64)
    args = parser.parse_args(argv)
    try:
        result = compare_runs(args.run_directories, strict=args.strict,
                              ipv4_prefix=args.ipv4_prefix, ipv6_prefix=args.ipv6_prefix)
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        return 0
    except CompatibilityError as exc:
        print(json.dumps({"error": "incompatible_experiments", "compatibility": exc.compatibility},
                         sort_keys=True), file=sys.stderr)
        return 2
    except HistoryError:
        print("Cannot read run history for comparison (unsupported schemas are rejected).", file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, UnicodeError):
        print("Configuration error: invalid comparison input or settings.", file=sys.stderr)
        return 2
