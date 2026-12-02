"""Explicit offline acceptance for three operator-supplied historical journals.

Arguments supply private paths; none are required by runtime or automated tests.
Only aggregate counts are printed. Output remains in the caller's private root.
"""

import argparse
import hashlib
import json
from pathlib import Path

from aioproxycheck.comparison import compare_runs
from aioproxycheck.legacy_import import import_curl
from aioproxycheck.reports import inventory_report


def sha256(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sources', nargs=3, type=Path)
    parser.add_argument('--output-root', required=True, type=Path)
    args = parser.parse_args()
    before = [sha256(path) for path in args.sources]
    directories = [import_curl(path, args.output_root) for path in args.sources]
    reports = [inventory_report(path) for path in directories]
    result = compare_runs(directories)
    counts = [r['observed']['unique_address_count'] for r in reports]
    attempts = [r['summary']['actual_attempts'] for r in reports]
    unchanged = before == [sha256(path) for path in args.sources]
    fingerprints = before == [r['historical']['manifest']['original_sha256'] for r in reports]
    unknown = all(all(value is None for value in r['historical']['unknown_metadata'].values()) for r in reports)
    union = result['union']['unique_address_count']
    intersection = result['intersection']['unique_address_count']
    prior_union = result['cumulative'][1]['cumulative_unique_count']
    new = result['cumulative'][2]['newly_observed']['unique_address_count']
    passed = (counts == [618, 599, 578] and attempts == [70012]*3
              and union == 639 and intersection == 526 and prior_union == 636 and new == 3
              and unchanged and fingerprints and unknown)
    print(json.dumps(dict(passed=passed, unique_counts=counts, attempts=attempts,
        union=union, intersection=intersection, prior_union=prior_union, run_three_new=new,
        originals_unchanged=unchanged, original_fingerprints_match=fingerprints,
        absent_metadata_unknown=unknown), sort_keys=True))
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
