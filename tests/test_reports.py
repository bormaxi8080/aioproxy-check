"""Offline journal-to-report acceptance, including corrupt prefixes and CLI."""

from datetime import datetime, timezone
from dataclasses import replace
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from aioproxycheck.analysis import DeclaredInventory
from aioproxycheck.contracts import Attempt, ContractError, Observation, RunConfig
from aioproxycheck.history import RunHistory, rebuild_summary
from aioproxycheck.reports import inventory_report, main
from aioproxycheck.sources import PoolConfig, SourceConfig, load_pool
from aioproxycheck.transport import AttemptResult, Endpoint, TransportSettings


class ReportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pool = await load_pool(PoolConfig(pool_id="test", sources=(SourceConfig(
            source_id="input", kind="stdin", location="-"),)),
            stdin=io.StringIO("http://demo:synthetic-secret@proxy.example.com:8080\n"))
        self.endpoint = Endpoint("https://echo.example.com/private-path?token=synthetic-token")
        config = RunConfig(run_id="run-1", pool_id="test", proxy_ids=(self.pool.snapshot.proxies[0].proxy_id,),
                           endpoints=(self.endpoint.origin,))
        self.owner = await RunHistory.create(self.root, config, self.pool.snapshot,
            settings=TransportSettings(), endpoints=(self.endpoint,))
        proxy = self.pool.snapshot.proxies[0]
        for i, ip in enumerate(["192.0.2.255", "192.0.2.0", "192.0.2.0", "2001:0db8::1", None]):
            attempt = Attempt(run_id=config.run_id, probe_id=f"probe-{i}", attempt_id=f"attempt-{i}",
                proxy_id=proxy.proxy_id, endpoint=self.endpoint.origin, endpoint_id=self.endpoint.endpoint_id,
                attempt_number=1, success=ip is not None, duration_seconds=0.01,
                error_stage="timeout" if ip is None else None, engine=self.owner.manifest.config.engine,
                engine_version=self.owner.manifest.config.engine_version, protocol=proxy.protocol,
                dns_mode=proxy.dns_mode, ip_family=self.owner.manifest.config.ip_family,
                connection_policy=self.owner.manifest.config.connection_policy)
            obs = Observation(run_id=config.run_id, attempt_id=attempt.attempt_id, proxy_id=proxy.proxy_id,
                              egress_ip=ip, observed_at=None if i == 0 else datetime(2026, 1, 1, tzinfo=timezone.utc)) if ip else None
            await self.owner.append(AttemptResult(attempt, obs, False, 0))
        await self.owner.close()

    def test_validated_report_counts_provenance_dates_and_read_only(self):
        before = {p.name: p.read_bytes() for p in self.owner.directory.iterdir()}
        with patch("socket.socket", side_effect=AssertionError("no network")):
            result = inventory_report(self.owner.directory)
        self.assertEqual(result["summary"], rebuild_summary(self.owner.directory).summary.to_dict())
        self.assertEqual(result["summary"]["actual_attempts"], 5)
        self.assertEqual(result["observed"]["observation_count"], 4)
        self.assertEqual(result["observed"]["unique_address_count"], 3)
        self.assertEqual(result["observed"]["ipv4"]["addresses"], ["192.0.2.0", "192.0.2.255"])
        self.assertEqual(result["observation_times"], dict(first_observed_at="2026-01-01T00:00:00Z",
            last_observed_at="2026-01-01T00:00:00Z", unknown_timestamp_count=1))
        self.assertEqual(result["provenance"]["input_fingerprint"], self.owner.manifest.input_fingerprint)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.owner.directory.iterdir()})
        for secret in ["synthetic-secret", "synthetic-token", "private-path"]:
            self.assertNotIn(secret, json.dumps(result))

    def test_corrupt_duplicate_record_and_truncated_tail_keep_only_valid_prefix(self):
        path = self.owner.directory / "observations.jsonl"
        lines = path.read_bytes().splitlines(keepends=True)
        for tail, issue in [(b'{"record_type":', "truncated_tail"),
                            (lines[0], "invalid_journal_record"), (b'{}\n', "invalid_journal_record")]:
            path.write_bytes(b"".join(lines[:2]) + tail)
            result = inventory_report(self.owner.directory)
            self.assertEqual(result["journal_issues"], [issue])
            self.assertEqual(result["summary"]["disposition"], "interrupted")
            self.assertEqual(result["observed"]["observation_count"], 2)
            self.assertEqual(result["valid_records"], 2)
        path.write_bytes(b"".join(lines))

    def test_cached_summary_ignored_and_interrupted_evidence_preserved(self):
        (self.owner.directory / "summary.json").write_text("synthetic-secret")
        path = self.owner.directory / "observations.jsonl"
        path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[:-1]))
        result = inventory_report(self.owner.directory)
        self.assertEqual(result["journal_issues"], ["missing_terminal_record"])
        self.assertEqual(result["observed"]["observation_count"], 4)
        self.assertNotIn("synthetic-secret", json.dumps(result))

    def test_declaration_pool_scope_and_cli(self):
        declaration = DeclaredInventory(pool_id="test", source_id="provider", source_fingerprint="b"*64,
            declared_at=datetime(2026, 1, 1, tzinfo=timezone.utc), cidrs=("192.0.2.0/24",))
        path = self.root / "declaration.json"
        path.write_text(declaration.to_json())
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.assertEqual(main([str(self.owner.directory), "--declared-inventory", str(path), "--ipv6-prefix", "48"]), 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report["declared_inventories"][0]["coverage"]["ipv4"]["observed_unique_in_declared"], 2)
        self.assertEqual(report["observed"]["ipv6"]["covering_groups"]["prefix_length"], 48)
        with self.assertRaises(ContractError):
            inventory_report(self.owner.directory, declarations=(replace(declaration, pool_id="other"),))

    def test_installed_dispatch_no_network_or_output_files_and_safe_errors(self):
        # Audit network operations while leaving SSL's socket subclass importable.
        script = "import sys; sys.addaudithook(lambda event, args: (_ for _ in ()).throw(RuntimeError('network forbidden')) if event in {'socket.connect', 'socket.getaddrinfo', 'socket.sendto'} else None); from aioproxycheck.cli import main; raise SystemExit(main())"
        done = subprocess.run([sys.executable, "-B", "-c", script, "report", str(self.owner.directory)],
                              cwd=self.root, capture_output=True, text=True, timeout=15)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["observed"]["unique_address_count"], 3)
        self.assertFalse((self.root / "actions.log").exists())
        for args, expected in [([str(self.root / "synthetic-secret")], 1),
                               ([str(self.owner.directory), "--ipv4-prefix", "33"], 2),
                               ([str(self.owner.directory), "--declared-inventory", str(self.root / "synthetic-secret")], 2)]:
            err = io.StringIO()
            with patch("sys.stderr", err):
                self.assertEqual(main(args), expected)
            self.assertNotIn("synthetic-secret", err.getvalue())
