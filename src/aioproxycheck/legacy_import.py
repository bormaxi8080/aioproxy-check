"""Read-only historical curl JSONL adapter and explicit schema-v1 import format.

This is not a modern transport journal: protocol, versions, retry linkage,
settings, completion and timestamp phase are unknown. External error text and
private endpoint/gateway strings are represented by hashes, never copied.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
from typing import ClassVar
from uuid import uuid4

from .analysis import InventoryBuilder, address
from .contracts import Record, _duration, _endpoint, _require, _token
from .history import HistoryError, MAX_JOURNAL_LINE_BYTES
from .sources import _digest
from .transport import Endpoint

FIELDS = {'row', 'iteration', 'endpoint', 'gateway', 'time_utc', 'duration',
          'curl_code', 'http_status', 'ip', 'error'}
UNKNOWN = ('engine_version', 'protocol', 'http_version', 'dns_mode', 'ip_family',
           'connection_policy', 'tls_verification', 'retries', 'timeouts',
           'concurrency', 'sampling_settings', 'pool_membership', 'completion',
           'logical_probe_count', 'timestamp_phase', 'duration_clock')


def digest(data):
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True, kw_only=True)
class LegacyRow(Record):
    record_type: ClassVar[str] = 'legacy_curl_row'
    sequence: int
    row: int
    iteration: int
    endpoint: str
    endpoint_sha256: str
    gateway_sha256: str
    time_utc: datetime | None
    duration: float | None
    curl_code: int
    http_status: str
    ip: str | None
    error_sha256: str | None

    def _validate(self):
        _require(self.sequence > 0 and self.row > 0 and self.iteration > 0)
        _endpoint(self.endpoint)
        for value in (self.endpoint_sha256, self.gateway_sha256):
            _digest(value)
        if self.error_sha256 is not None:
            _digest(self.error_sha256)
        _duration(self.duration)
        _require(0 <= self.curl_code <= 255)
        _require(len(self.http_status) == 3 and self.http_status.isascii()
                 and self.http_status.isdigit()
                 and (self.http_status == '000' or 100 <= int(self.http_status) <= 599))
        if self.ip is not None:
            object.__setattr__(self, 'ip', str(address(self.ip)))
            _require(self.curl_code == 0 and 200 <= int(self.http_status) < 300)


@dataclass(frozen=True, kw_only=True)
class LegacyManifest(Record):
    record_type: ClassVar[str] = 'legacy_curl_manifest'
    run_id: str
    imported_at: datetime
    importer_version: str
    original_sha256: str
    journal_sha256: str
    row_count: int
    engine: str = 'curl'

    def _validate(self):
        _token(self.run_id)
        _token(self.importer_version)
        _digest(self.original_sha256)
        _digest(self.journal_sha256)
        _require(self.engine == 'curl' and self.row_count > 0)


def adapt_row(data, sequence):
    """Validate original fields; reject unrecorded or contradictory evidence."""
    _require(type(data) is dict and set(data) == FIELDS)
    for name in ('endpoint', 'gateway', 'time_utc', 'http_status', 'ip', 'error'):
        _require(type(data[name]) is str or (name in {'time_utc', 'ip', 'error'} and data[name] is None))
    _require(bool(data['gateway']) and bool(data['endpoint']))
    when = data['time_utc']
    if when is not None:
        when = datetime.fromisoformat(when.replace('Z', '+00:00'))
    endpoint = Endpoint(data['endpoint'])
    return LegacyRow(sequence=sequence, row=data['row'], iteration=data['iteration'],
        endpoint=endpoint.origin, endpoint_sha256=digest(data['endpoint'].encode()),
        gateway_sha256=digest(data['gateway'].encode()), time_utc=when,
        duration=data['duration'], curl_code=data['curl_code'], http_status=data['http_status'],
        ip=data['ip'] or None,
        error_sha256=digest(data['error'].encode()) if data['error'] is not None else None)


def _lines(stream):
    while line := stream.readline(MAX_JOURNAL_LINE_BYTES + 1):
        _require(len(line) <= MAX_JOURNAL_LINE_BYTES and line.endswith(b'\n'))
        yield line


def import_curl(source, history_root, *, run_id=None):
    """Stream a local source into a new exclusive directory; never write source.

    No original paths or raw errors are stored. Incomplete/invalid input fails
    closed, leaving no committed manifest; partial output is retained for audit.
    Import completion only proves every supplied row was read, not run completion.
    """
    try:
        run_id = run_id or 'legacy-' + uuid4().hex
        _token(run_id)
        directory = Path(history_root) / run_id
        # Open source before creating output. Exclusive files cannot alias source.
        with Path(source).open('rb') as original:
            directory.mkdir(parents=True, exist_ok=False, mode=0o700)
            raw_hash = hashlib.sha256()
            journal_hash = hashlib.sha256()
            count = 0
            with (directory / 'observations.jsonl').open('xb') as output:
                for count, line in enumerate(_lines(original), 1):
                    raw_hash.update(line)
                    row = adapt_row(json.loads(line), count)
                    encoded = (row.to_json() + '\n').encode()
                    output.write(encoded)
                    journal_hash.update(encoded)
                output.flush()
                os.fsync(output.fileno())
            _require(count > 0)
            # Detect source changes during import; original hash covers exact bytes.
            original.seek(0)
            _require(hashlib.file_digest(original, 'sha256').hexdigest() == raw_hash.hexdigest())
        manifest = LegacyManifest(run_id=run_id, imported_at=datetime.now(timezone.utc),
            importer_version=version('aioproxy-check'), original_sha256=raw_hash.hexdigest(),
            journal_sha256=journal_hash.hexdigest(), row_count=count)
        with (directory / 'manifest.json').open('x', encoding='utf-8') as output:
            output.write(manifest.to_json() + '\n')
            output.flush()
            os.fsync(output.fileno())
        return directory
    except (OSError, ValueError, TypeError, AttributeError, UnicodeError):
        raise HistoryError('Cannot import historical curl journal.') from None


def legacy_report(directory, *, ipv4_prefix=24, ipv6_prefix=64):
    """Validate imported journal hash/count/schema, then derive exact evidence."""
    try:
        directory = Path(directory)
        manifest = LegacyManifest.from_json((directory / 'manifest.json').read_text(encoding='utf-8'))
        builder = InventoryBuilder()
        failed = unknown = count = 0
        first = last = None
        fingerprint = hashlib.sha256()
        with (directory / 'observations.jsonl').open('rb') as stream:
            for count, line in enumerate(_lines(stream), 1):
                fingerprint.update(line)
                row = LegacyRow.from_json(line)
                _require(row.sequence == count)
                if row.time_utc is not None:
                    first = min(first, row.time_utc) if first else row.time_utc
                    last = max(last, row.time_utc) if last else row.time_utc
                if row.ip is not None:
                    builder.add_ip(row.ip)
                    if row.time_utc is None:
                        builder.unknown_times += 1
                    else:
                        builder.first = min(builder.first, row.time_utc) if builder.first else row.time_utc
                        builder.last = max(builder.last, row.time_utc) if builder.last else row.time_utc
                elif row.curl_code != 0 or int(row.http_status) >= 400:
                    failed += 1
                else:
                    unknown += 1
        _require(count == manifest.row_count and fingerprint.hexdigest() == manifest.journal_sha256)
        observed = builder.inventory(ipv4_prefix=ipv4_prefix, ipv6_prefix=ipv6_prefix)
        iso = lambda when: when.isoformat().replace('+00:00', 'Z') if when else None
        provenance = dict.fromkeys(('pool_id', 'membership_fingerprint', 'credential_fingerprint',
            'configuration_fingerprint', 'settings_fingerprint', 'engine_version', 'software_version',
            'config_schema_version', 'started_at', 'parent_run_id'))
        provenance.update(run_id=manifest.run_id, engine='curl',
                          input_fingerprint=manifest.original_sha256, manifest_schema_version=1)
        return dict(schema_version=1, record_type='inventory_report', provenance=provenance,
            summary=dict(record_type='legacy_summary', schema_version=1, run_id=manifest.run_id,
                disposition='unknown', logical_probes=None, actual_attempts=count,
                successful_attempts=observed['observation_count'], failed_attempts=failed,
                unknown_attempts=unknown, unique_egress_ips=observed['unique_address_count'],
                started_at=None, ended_at=None, duration_seconds=None,
                stop_reason='historical_completion_unknown'),
            journal_issues=[], valid_records=count, observed=observed, declared_inventories=[],
            observation_times=dict(first_observed_at=iso(builder.first), last_observed_at=iso(builder.last),
                                   unknown_timestamp_count=builder.unknown_times),
            historical=dict(manifest=manifest.to_dict(), unknown_metadata=dict.fromkeys(UNKNOWN),
                            first_recorded_time_utc=iso(first), last_recorded_time_utc=iso(last)),
            limitations=['Historical run completion, logical probe/retry grouping and settings are unknown.',
                         'Recorded UTC times have unknown phase; durations have unknown clock provenance.',
                         'Endpoint and gateway hashes preserve identity, not account or pool membership.',
                         'Raw external errors and private locations are omitted; original bytes are fingerprinted.',
                         'Observed addresses do not prove independent assignments or pool completeness.'])
    except (OSError, ValueError, TypeError, AttributeError, UnicodeError):
        raise HistoryError('Cannot read historical curl import.') from None


def main(argv):
    import argparse
    import sys

    class Parser(argparse.ArgumentParser):
        def error(self, message):
            self.exit(2, 'Configuration error: invalid import arguments.\n')

    parser = Parser(prog='aioproxy import-curl', description='Offline read-only legacy curl JSONL import.')
    parser.add_argument('source')
    parser.add_argument('--history-root', default='.local/runs')
    args = parser.parse_args(argv)
    try:
        directory = import_curl(args.source, args.history_root)
        print(json.dumps({'run_id': directory.name, 'imported': True}))
        return 0
    except HistoryError:
        print('Historical import failed; no completed import is confirmed.', file=sys.stderr)
        return 1
