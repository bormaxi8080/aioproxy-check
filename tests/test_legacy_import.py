"""Synthetic historical import, immutable inputs and explicit provenance gaps."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from aioproxycheck.comparison import CompatibilityError, compare_runs
from aioproxycheck.history import HistoryError
from aioproxycheck.legacy_import import LegacyManifest, LegacyRow, adapt_row, import_curl
from aioproxycheck.reports import inventory_report

FIXTURE = Path(__file__).parent / 'fixtures' / 'legacy-curl.jsonl'


class LegacyImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'input.jsonl'
        self.source.write_bytes(FIXTURE.read_bytes())
        self.row = json.loads(self.source.read_text().splitlines()[0])

    def write(self, rows):
        self.source.write_text(''.join(json.dumps(row) + '\n' for row in rows))

    def test_read_only_hashes_counts_row_evidence_and_unknown_metadata(self):
        before = self.source.read_bytes()
        with patch('socket.socket.connect', side_effect=AssertionError('network forbidden')):
            directory = import_curl(self.source, self.root / 'runs')
            result = inventory_report(directory)
        self.assertEqual(self.source.read_bytes(), before)
        manifest = LegacyManifest.from_json((directory / 'manifest.json').read_text())
        self.assertEqual(manifest.original_sha256, hashlib.sha256(before).hexdigest())
        self.assertEqual(manifest.journal_sha256,
                         hashlib.sha256((directory / 'observations.jsonl').read_bytes()).hexdigest())
        self.assertEqual(manifest.row_count, 4)
        self.assertEqual(result['summary']['actual_attempts'], 4)
        self.assertEqual(result['summary']['successful_attempts'], 3)
        self.assertEqual(result['summary']['failed_attempts'], 1)
        self.assertEqual(result['summary']['logical_probes'], None)
        self.assertEqual(result['summary']['disposition'], 'unknown')
        self.assertEqual(result['observed']['unique_address_count'], 2)
        self.assertEqual(result['observed']['ipv4']['addresses'], ['192.0.2.0'])
        self.assertEqual(result['observed']['ipv6']['addresses'], ['2001:db8::1'])
        self.assertEqual(result['observation_times']['unknown_timestamp_count'], 1)
        self.assertTrue(all(v is None for v in result['historical']['unknown_metadata'].values()))
        self.assertIsNone(result['provenance']['engine_version'])
        rows = [LegacyRow.from_json(line) for line in (directory / 'observations.jsonl').read_text().splitlines()]
        self.assertEqual([(r.row, r.iteration) for r in rows], [(1,1), (1,2), (2,1), (2,2)])
        self.assertEqual(rows[1].curl_code, 28)
        self.assertEqual(rows[1].http_status, '000')
        self.assertEqual(rows[1].duration, 2.5)
        self.assertEqual(rows[0].gateway_sha256, rows[1].gateway_sha256)
        self.assertEqual(rows[0].time_utc.isoformat(), self.row['time_utc'])
        # Imported artifacts are independent of the original location.
        self.source.unlink()
        self.assertEqual(inventory_report(directory), result)

    def test_comparison_exact_three_run_sets_reject_unknown_settings(self):
        sets = [['192.0.2.0','192.0.2.1'], ['192.0.2.1','192.0.2.2'], ['192.0.2.1','192.0.2.255']]
        paths = []
        for n, values in enumerate(sets):
            self.write([dict(self.row, ip=ip, row=i+1) for i, ip in enumerate(values)])
            paths.append(import_curl(self.source, self.root, run_id=f'import-{n}'))
        result = compare_runs(paths)
        self.assertEqual(result['union']['unique_address_count'], 4)
        self.assertEqual(result['intersection']['ipv4']['addresses'], ['192.0.2.1'])
        self.assertEqual(result['cumulative'][2]['newly_observed']['ipv4']['addresses'], ['192.0.2.255'])
        self.assertFalse(result['compatibility']['strict_compatible'])
        self.assertTrue(all(v is None for v in result['runs'][0]['historical']['unknown_metadata'].values()))
        self.assertEqual(len(result['compatibility']['incomplete_run_ids']), 3)
        with self.assertRaises(CompatibilityError):
            compare_runs(paths, strict=True)

    def test_private_strings_paths_and_external_errors_are_not_exported(self):
        self.write([dict(self.row, endpoint='https://echo.example.com/private?token=synthetic-token',
                         gateway='http://demo:synthetic-password@proxy.example.com:8080',
                         error='Synthetic secret-error with private data')])
        directory = import_curl(self.source, self.root / 'runs')
        text = '\n'.join(p.read_text() for p in directory.iterdir()) + json.dumps(inventory_report(directory))
        for secret in ['synthetic-token','synthetic-password','secret-error','/private',str(self.source)]:
            self.assertNotIn(secret, text)
        self.assertIn('error_sha256', text)
        self.assertIn('https://echo.example.com', text)

    def test_malformed_fields_and_contradictions_fail_closed(self):
        for change in [dict(row=True), dict(iteration=0), dict(duration=-1), dict(duration=float('nan')),
                       dict(time_utc='2026-01-01T00:00:00'), dict(time_utc='2026-01-01T01:00:00+01:00'),
                       dict(curl_code=28), dict(http_status='403'), dict(ip='invalid-secret'),
                       dict(ip='fe80::1%eth0'), dict(curl_code='0'), dict(http_status=200),
                       dict(endpoint='secret-invalid'), dict(gateway=''), dict(extra='unsupported')]:
            with self.subTest(fields=list(change)):
                with self.assertRaises((ValueError, TypeError)):
                    adapt_row(dict(self.row, **change), 1)
        for data in [b'', b'{}\n', json.dumps(self.row).encode(), b'{' + b'x'*65536 + b'\n']:
            self.source.write_bytes(data)
            destination = self.root / ('invalid-' + str(len(data)))
            with self.assertRaises(HistoryError):
                import_curl(self.source, destination)
            self.assertFalse(list(destination.glob('*/manifest.json')))
            self.assertEqual(self.source.read_bytes(), data)

    def test_failed_unknown_and_missing_ip_remain_distinct(self):
        rows = [dict(self.row, ip=None, curl_code=7, http_status='000'),
                dict(self.row, ip=None, http_status='403'), dict(self.row, ip=None)]
        self.write(rows)
        directory = import_curl(self.source, self.root / 'runs')
        summary = inventory_report(directory)['summary']
        self.assertEqual((summary['actual_attempts'],summary['failed_attempts'],summary['unknown_attempts']), (3,2,1))

    def test_existing_directory_and_invalid_run_id_never_overwrite(self):
        directory = import_curl(self.source, self.root / 'runs', run_id='same')
        before = {p.name:p.read_bytes() for p in directory.iterdir()}
        for name in ['same','../escape']:
            with self.assertRaises(HistoryError):
                import_curl(self.source, self.root / 'runs', run_id=name)
        self.assertEqual(before, {p.name:p.read_bytes() for p in directory.iterdir()})

    def test_tamper_truncation_sequence_schema_and_manifest_hash_are_rejected(self):
        directory = import_curl(self.source, self.root / 'runs')
        journal = directory / 'observations.jsonl'
        original = journal.read_bytes()
        first = json.loads(original.splitlines()[0])
        for change in [dict(sequence=2), dict(schema_version=999), dict(duration=-1)]:
            journal.write_text(json.dumps(dict(first, **change))+'\n')
            with self.assertRaises(HistoryError): inventory_report(directory)
        for raw in [original[:-1], original.splitlines(keepends=True)[0], original.replace(b'0.25',b'0.26')]:
            journal.write_bytes(raw)
            with self.assertRaises(HistoryError): inventory_report(directory)
        journal.write_bytes(original)
        manifest_path = directory / 'manifest.json'
        data = json.loads(manifest_path.read_text()); data['schema_version'] = 999
        manifest_path.write_text(json.dumps(data))
        with self.assertRaises(HistoryError): inventory_report(directory)

    def test_cli_import_report_compare_and_safe_failures_without_network(self):
        script = "import sys; sys.addaudithook(lambda event,args: (_ for _ in ()).throw(RuntimeError('network forbidden')) if event in {'socket.connect','socket.getaddrinfo','socket.sendto'} else None); from aioproxycheck.cli import main; raise SystemExit(main())"
        def cli(*args):
            return subprocess.run([sys.executable,'-B','-c',script,*map(str,args)], cwd=self.root,
                                  capture_output=True,text=True,timeout=15)
        runs = self.root / 'runs'
        result = cli('import-curl',self.source,'--history-root',runs)
        self.assertEqual(result.returncode,0,result.stderr)
        directory = runs / json.loads(result.stdout)['run_id']
        self.assertEqual(cli('report',directory).returncode,0)
        other = import_curl(self.source,runs)
        self.assertEqual(cli('compare',directory,other).returncode,0)
        self.assertEqual(cli('compare',directory,other,'--strict').returncode,2)
        result = cli('import-curl',self.root/'synthetic-secret')
        self.assertEqual(result.returncode,1)
        self.assertNotIn('synthetic-secret',result.stderr)
        self.assertFalse((self.root/'actions.log').exists())
