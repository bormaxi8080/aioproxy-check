"""Offline durable history acceptance with synthetic inputs and loopback I/O."""

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import tempfile
import subprocess
import sys
import threading
import unittest
from unittest.mock import AsyncMock, patch

from aioproxycheck.contracts import Attempt, ContractError, Observation, Probe, RunConfig
from aioproxycheck.history import HistoryError, JournalEnd, RunHistory, RunManifest, rebuild_summary
from aioproxycheck.sources import PoolConfig, SourceAccess, SourceConfig, load_pool
from aioproxycheck.transport import AttemptResult, Endpoint, Transport, TransportSettings
import aioproxycheck.history as history


class HistoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.private = "http://demo:synthetic-password@proxy.example.com:8080"
        self.pool = await load_pool(PoolConfig(
            pool_id="synthetic", sources=(SourceConfig(
                source_id="input", kind="stdin", location="-", credential_ref="private-account"),)),
            stdin=io.StringIO(self.private + "\n"))
        self.endpoints = (Endpoint("https://echo.example.com/private-path?token=synthetic-token"),)
        self.settings = TransportSettings(retries=2)
        self.config = RunConfig(run_id="run-1", pool_id="synthetic",
                                proxy_ids=tuple(p.proxy_id for p in self.pool.snapshot.proxies),
                                endpoints=tuple(e.origin for e in self.endpoints), concurrency=4,
                                max_requests=50)

    async def create(self, **kwargs):
        return await RunHistory.create(self.root, kwargs.pop("config", self.config),
                                       self.pool.snapshot, settings=self.settings,
                                       endpoints=self.endpoints, **kwargs)

    def result(self, owner, number=1, *, success=True, ip="203.0.113.7", probe="probe-1", retry=0):
        config, proxy = owner.manifest.config, self.pool.snapshot.proxies[0]
        attempt = Attempt(
            run_id=config.run_id, probe_id=probe, attempt_id=f"attempt-{number}",
            proxy_id=proxy.proxy_id, endpoint=self.endpoints[0].origin,
            endpoint_id=self.endpoints[0].endpoint_id, attempt_number=number,
            started_at=datetime.now(timezone.utc), duration_seconds=0.02,
            success=success, http_status=200 if success else None,
            error_stage=None if success else "timeout" if success is False else "cancelled",
            engine=config.engine, engine_version=config.engine_version, protocol=proxy.protocol,
            dns_mode=proxy.dns_mode, ip_family=config.ip_family,
            connection_policy=config.connection_policy)
        observation = Observation(run_id=config.run_id, attempt_id=attempt.attempt_id,
                                  proxy_id=proxy.proxy_id, egress_ip=ip,
                                  observed_at=datetime.now(timezone.utc)) if success else None
        return AttemptResult(attempt, observation, success is False, retry)

    async def test_durable_retry_failure_and_rebuild_equivalence(self):
        owner = await self.create()
        async with owner:
            await owner.append(self.result(owner, success=False))
            # append acknowledges a complete newline record visible on disk.
            running = rebuild_summary(owner.directory)
            self.assertEqual(running.summary.actual_attempts, 1)
            self.assertEqual(running.issues, ("missing_terminal_record",))
            await owner.append(self.result(owner, 2, retry=1))
            await owner.append(self.result(owner, 3, probe="probe-2", ip="2001:0db8::1"))
        rebuilt = rebuild_summary(owner.directory)
        self.assertEqual(rebuilt.issues, ())
        # A crash between the terminal fsync and manifest replacement leaves
        # a stale running manifest, but the terminal journal stays authoritative.
        manifest_path = owner.directory / "manifest.json"
        manifest_path.write_text(replace(owner.manifest, disposition="running").to_json())
        self.assertEqual(rebuild_summary(owner.directory), rebuilt)
        manifest_path.write_text(owner.manifest.to_json())
        self.assertEqual((rebuilt.summary.logical_probes, rebuilt.summary.actual_attempts,
                          rebuilt.summary.successful_attempts, rebuilt.summary.failed_attempts,
                          rebuilt.summary.unique_egress_ips), (2, 3, 2, 1, 2))
        self.assertEqual(json.loads((owner.directory / "summary.json").read_text()), rebuilt.summary.to_dict())
        self.assertEqual(RunManifest.from_json((owner.directory / "manifest.json").read_text()).disposition,
                         "completed")
        (owner.directory / "summary.json").write_text("untrusted stale cache")
        self.assertEqual(rebuild_summary(owner.directory), rebuilt)
        self.assertEqual(await owner.close(), rebuilt)

    async def test_exclusive_runs_preserve_all_previous_files(self):
        first = await self.create()
        await first.close()
        before = {p.name: p.read_bytes() for p in first.directory.iterdir()}
        with self.assertRaises(HistoryError):
            await self.create()
        other = await self.create(config=replace(self.config, run_id="run-2"))
        await other.close()
        self.assertNotEqual(first.directory, other.directory)
        self.assertEqual(before, {p.name: p.read_bytes() for p in first.directory.iterdir()})
        self.assertTrue((other.directory / "run.log").exists())

    async def test_manifest_roundtrip_normalization_and_fingerprints(self):
        owner = await self.create()
        await owner.close()
        m = owner.manifest
        self.assertEqual(RunManifest.from_json(m.to_json()), m)
        self.assertEqual(m.config.timeout_seconds, self.settings.total_timeout)
        self.assertEqual(m.policy.endpoints[0].endpoint_id, self.endpoints[0].endpoint_id)
        other = await self.create(config=replace(self.config, run_id="run-2"))
        await other.close()
        self.assertEqual(m.settings_fingerprint, other.manifest.settings_fingerprint)
        self.assertEqual(m.input_fingerprint, other.manifest.input_fingerprint)
        changed = await RunHistory.create(
            self.root, replace(self.config, run_id="run-3"), self.pool.snapshot,
            settings=replace(self.settings, read_timeout=12), endpoints=self.endpoints)
        await changed.close()
        self.assertNotEqual(m.settings_fingerprint, changed.manifest.settings_fingerprint)
        changed_target = await RunHistory.create(
            self.root, replace(self.config, run_id="run-4"), self.pool.snapshot,
            settings=self.settings, endpoints=(Endpoint("https://echo.example.com/other?token=other"),))
        await changed_target.close()
        self.assertNotEqual(m.settings_fingerprint, changed_target.manifest.settings_fingerprint)
        data = m.to_dict()
        data["settings_fingerprint"] = "0" * 64
        with self.assertRaises(ContractError):
            RunManifest.from_dict(data)

    async def test_all_artifacts_and_errors_omit_private_material(self):
        owner = await self.create()
        async with owner:
            await owner.append(self.result(owner))
        for path in owner.directory.iterdir():
            data = path.read_text()
            for secret in ("synthetic-password", "synthetic-token", "private-path", "private-account", self.private):
                self.assertNotIn(secret, data, path.name)
        with patch.object(history, "_append_record", side_effect=OSError("synthetic-password")):
            failed = await self.create(config=replace(self.config, run_id="run-failure"))
            with self.assertRaises(HistoryError) as error:
                await failed.append(self.result(failed))
            self.assertNotIn("synthetic-password", str(error.exception))
            with self.assertRaises(HistoryError):
                await failed.close()
        for path in failed.directory.iterdir():
            self.assertNotIn("synthetic-password", path.read_text())

    async def test_secret_bearing_source_url_is_absent_from_history(self):
        url = "https://source.example.com/private-source?api_key=synthetic-source-token"
        with patch("aioproxycheck.sources._read_source", new=AsyncMock(return_value=self.private.encode())):
            pool = await load_pool(PoolConfig(pool_id="synthetic", sources=(
                SourceConfig(source_id="remote", kind="url", location=url,
                             credential_ref="private-source-account"),)),
                access=SourceAccess(run_id="run-1", allowed_urls=frozenset({url}), max_requests=1))
        owner = await RunHistory.create(self.root, self.config, pool.snapshot,
                                        settings=self.settings, endpoints=self.endpoints)
        async with owner:
            await owner.append(self.result(owner))
        for artifact in owner.directory.iterdir():
            for secret in (url, "private-source", "synthetic-source-token", "synthetic-password"):
                self.assertNotIn(secret, artifact.read_text(), artifact.name)

    async def test_truncated_tail_and_valid_json_without_newline(self):
        owner = await self.create()
        async with owner:
            await owner.append(self.result(owner))
        journal = owner.directory / "observations.jsonl"
        lines = journal.read_bytes().splitlines(keepends=True)
        for tail in (lines[-1][:-1], lines[-1][:20], b'{"record_type":'):
            journal.write_bytes(lines[0] + tail)
            before = journal.read_bytes()
            rebuilt = rebuild_summary(owner.directory)
            self.assertEqual(rebuilt.summary.disposition, "interrupted")
            self.assertEqual(rebuilt.summary.actual_attempts, 1)
            self.assertEqual(rebuilt.issues, ("truncated_tail",))
            self.assertIsNone(rebuilt.summary.ended_at)
            self.assertEqual(journal.read_bytes(), before)

    async def test_corruption_sequence_duplicate_and_post_terminal_records(self):
        owner = await self.create()
        async with owner:
            await owner.append(self.result(owner))
        journal = owner.directory / "observations.jsonl"
        lines = journal.read_bytes().splitlines(keepends=True)
        duplicate = json.loads(lines[0]); duplicate["sequence"] = 2
        wrong_sequence = json.loads(lines[-1]); wrong_sequence["sequence"] = 20
        for data in (b"not json\n", b"[]\n", b"\xff\n", json.dumps(duplicate).encode() + b"\n",
                     json.dumps(wrong_sequence).encode() + b"\n"):
            journal.write_bytes(lines[0] + data)
            rebuilt = rebuild_summary(owner.directory)
            self.assertEqual(rebuilt.issues, ("invalid_journal_record",))
            self.assertEqual(rebuilt.summary.actual_attempts, 1)
            self.assertEqual(rebuilt.summary.disposition, "interrupted")
        journal.write_bytes(b"".join(lines) + lines[0])
        self.assertEqual(rebuild_summary(owner.directory).issues, ("invalid_journal_record",))

    async def test_oversized_tail_and_missing_manifest_fail_safely(self):
        owner = await self.create()
        await owner.close()
        (owner.directory / "observations.jsonl").write_bytes(b"x" * (history.MAX_JOURNAL_LINE_BYTES + 1))
        self.assertEqual(rebuild_summary(owner.directory).issues, ("journal_record_too_large",))
        (owner.directory / "manifest.json").unlink()
        with self.assertRaisesRegex(HistoryError, "Cannot rebuild"):
            rebuild_summary(owner.directory)

    async def test_context_exception_interrupts_without_exception_text(self):
        owner = await self.create()
        with self.assertRaisesRegex(RuntimeError, "synthetic-token"):
            async with owner:
                await owner.append(self.result(owner))
                raise RuntimeError("synthetic-token")
        rebuilt = rebuild_summary(owner.directory)
        self.assertEqual(rebuilt.summary.stop_reason, "execution_failure")
        self.assertEqual(rebuilt.summary.disposition, "interrupted")
        self.assertEqual(rebuilt.issues, ())
        self.assertTrue(all("synthetic-token" not in p.read_text() for p in owner.directory.iterdir()))

    async def test_cancelled_context_preserves_completed_attempts(self):
        owner = await self.create()
        ready = asyncio.Event()
        async def run():
            async with owner:
                await owner.append(self.result(owner))
                ready.set()
                await asyncio.Future()
        task = asyncio.create_task(run())
        await ready.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        rebuilt = rebuild_summary(owner.directory)
        self.assertEqual(rebuilt.summary.actual_attempts, 1)
        self.assertEqual((rebuilt.summary.disposition, rebuilt.summary.stop_reason), ("interrupted", "cancelled"))

    async def test_unknown_cancelled_attempt_is_not_a_failed_request_or_completion(self):
        owner = await self.create()
        await owner.append(self.result(owner, success=None))
        rebuilt = await owner.close()
        self.assertEqual((rebuilt.summary.unknown_attempts, rebuilt.summary.failed_attempts), (1, 0))
        self.assertEqual((rebuilt.summary.disposition, rebuilt.summary.stop_reason),
                         ("interrupted", "unknown_attempts"))

    async def test_bounded_backpressure_cancelled_append_and_close_drain(self):
        owner = await self.create(queue_size=2)
        started, release = threading.Event(), threading.Event()
        original = history._append_record
        def blocked(stream, record):
            started.set()
            if not release.wait(5):
                raise OSError("test write gate timed out")
            original(stream, record)
        with patch.object(history, "_append_record", side_effect=blocked):
            tasks = [asyncio.create_task(owner.append(self.result(owner, n))) for n in range(1, 9)]
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            # The active writer is gated; all producers are blocked at capacity/durability.
            for _ in range(3):
                await asyncio.sleep(0)
            self.assertEqual(owner._queue.qsize(), 2)
            self.assertTrue(all(not t.done() for t in tasks))
            tasks[-1].cancel()
            close = asyncio.create_task(owner.close(disposition="interrupted", stop_reason="cancelled"))
            await asyncio.sleep(0)
            close.cancel()
            release.set()
            results = await asyncio.gather(*tasks, return_exceptions=True)
            self.assertIsInstance(results[-1], asyncio.CancelledError)
            with self.assertRaises(asyncio.CancelledError):
                await close
        rebuilt = rebuild_summary(owner.directory)
        self.assertEqual(rebuilt.summary.actual_attempts, 8)
        self.assertEqual(rebuilt.summary.unique_egress_ips, 1)
        self.assertEqual(rebuilt.summary.disposition, "interrupted")
        self.assertTrue(owner._writer.done())
        with self.assertRaises(HistoryError):
            await owner.append(self.result(owner, 9))

    async def test_writer_failure_drains_waiters_and_never_completes(self):
        owner = await self.create(queue_size=1)
        await owner.append(self.result(owner))
        def broken(stream, record):
            stream.write(b'{"partial":')
            stream.flush()
            raise OSError("synthetic-token")
        with patch.object(history, "_append_record", side_effect=broken):
            results = await asyncio.wait_for(asyncio.gather(*(
                owner.append(self.result(owner, n)) for n in range(2, 9)), return_exceptions=True), 5)
            self.assertTrue(all(isinstance(r, HistoryError) for r in results))
            with self.assertRaises(HistoryError):
                await owner.close()
        rebuilt = rebuild_summary(owner.directory)
        self.assertEqual(rebuilt.summary.actual_attempts, 1)
        self.assertEqual(rebuilt.issues, ("truncated_tail",))
        self.assertEqual(rebuilt.summary.disposition, "interrupted")
        self.assertTrue(owner._writer.done())
        self.assertEqual(owner.manifest.disposition, "interrupted")

    async def test_fsync_failure_is_not_acknowledged(self):
        owner = await self.create()
        with patch.object(history.os, "fsync", side_effect=OSError("synthetic-token")):
            with self.assertRaises(HistoryError):
                await owner.append(self.result(owner))
        with self.assertRaises(HistoryError):
            await owner.close()
        self.assertEqual(rebuild_summary(owner.directory).summary.disposition, "interrupted")

    async def test_terminal_write_error_never_confirms_completion(self):
        owner = await self.create()
        await owner.append(self.result(owner))
        original = history._append_record
        def uncertain_terminal(stream, record):
            original(stream, record)
            if isinstance(record, JournalEnd):
                raise OSError("synthetic-token")
        with patch.object(history, "_append_record", side_effect=uncertain_terminal):
            with self.assertRaises(HistoryError):
                await owner.close()
        rebuilt = rebuild_summary(owner.directory)
        self.assertEqual(rebuilt.summary.disposition, "interrupted")
        self.assertEqual(rebuilt.issues, ("completion_not_confirmed",))
        self.assertEqual(owner.manifest.disposition, "interrupted")

    async def test_summary_publish_failure_does_not_change_authoritative_journal(self):
        owner = await self.create()
        await owner.append(self.result(owner))
        original = history._atomic_record
        def fail_summary(path, record):
            if path.name == "summary.json":
                raise OSError("synthetic-token")
            original(path, record)
        with patch.object(history, "_atomic_record", side_effect=fail_summary):
            with self.assertRaisesRegex(HistoryError, "Cannot finalize"):
                await owner.close()
        self.assertEqual(rebuild_summary(owner.directory).summary.disposition, "completed")
        self.assertTrue(owner._writer.done())

    async def test_manifest_mismatch_duplicate_and_invalid_observation_rejected(self):
        for change in (lambda r: replace(r, attempt=replace(r.attempt, run_id="other")),
                       lambda r: replace(r, attempt=replace(r.attempt, endpoint_id="other")),
                       lambda r: replace(r, attempt=replace(r.attempt, connection_policy="reuse")),
                       lambda r: replace(r, retry_number=3)):
            owner = await self.create(config=replace(self.config, run_id="run-" + str(id(change))))
            with self.assertRaises(HistoryError):
                await owner.append(change(self.result(owner, success=False)))
            with self.assertRaises(HistoryError):
                await owner.close()
        owner = await self.create()
        result = self.result(owner)
        with self.assertRaises(HistoryError):
            await owner.append(replace(result, observation=None))
        await owner.append(result)
        with self.assertRaises(HistoryError):
            await owner.append(result)
        with self.assertRaises(HistoryError):
            await owner.close()
        self.assertEqual(rebuild_summary(owner.directory).summary.actual_attempts, 1)

    async def test_process_exit_without_terminal_is_interrupted_and_import_is_harmless(self):
        script = """
import asyncio, io, os, sys
from pathlib import Path
from aioproxycheck.history import RunHistory
from aioproxycheck.sources import PoolConfig, SourceAccess, SourceConfig, load_pool
from aioproxycheck.contracts import Attempt, RunConfig
from aioproxycheck.transport import AttemptResult, Endpoint, TransportSettings
assert list(Path('.').iterdir()) == []
async def crash():
    pool = await load_pool(PoolConfig(pool_id='synthetic', sources=(
        SourceConfig(source_id='stdin', kind='stdin', location='-'),)),
        stdin=io.StringIO('http://proxy.example.com:8080'))
    owner = await RunHistory.create('.', RunConfig(run_id='crashed',
        proxy_ids=tuple(p.proxy_id for p in pool.snapshot.proxies),
        endpoints=('https://echo.example.com',)), pool.snapshot,
        settings=TransportSettings(), endpoints=(Endpoint('https://echo.example.com/ip'),))
    c, p = owner.manifest.config, pool.snapshot.proxies[0]
    a = Attempt(run_id=c.run_id, probe_id='probe-1', attempt_id='attempt-1',
        proxy_id=p.proxy_id, endpoint=c.endpoints[0],
        endpoint_id=owner.manifest.policy.endpoints[0].endpoint_id,
        success=False, error_stage='timeout', engine=c.engine,
        engine_version=c.engine_version, protocol=p.protocol, dns_mode=p.dns_mode,
        ip_family=c.ip_family, connection_policy=c.connection_policy)
    await owner.append(AttemptResult(a, None, True, 0))
    os._exit(17)
asyncio.run(crash())
"""
        result = await asyncio.to_thread(subprocess.run, [sys.executable, "-B", "-c", script],
                                         cwd=self.root, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 17, result.stderr.decode())
        recovered = rebuild_summary(self.root / "crashed")
        self.assertEqual(recovered.issues, ("missing_terminal_record",))
        self.assertEqual(recovered.summary.disposition, "interrupted")
        self.assertEqual((recovered.summary.actual_attempts, recovered.summary.failed_attempts), (1, 1))
        self.assertIsNone(recovered.summary.ended_at)
        self.assertIsNone(recovered.summary.duration_seconds)

    async def test_verification_results_count_one_probe_and_two_egresses(self):
        owner = await self.create(endpoint_strategy="verify")
        async with owner:
            await owner.append(self.result(owner, 1))
            await owner.append(self.result(owner, 2, ip="198.51.100.8"))
        rebuilt = rebuild_summary(owner.directory)
        self.assertEqual((rebuilt.summary.logical_probes, rebuilt.summary.actual_attempts,
                          rebuilt.summary.unique_egress_ips), (1, 2, 2))

    async def test_configuration_rejected_before_directory_creation(self):
        for size in (0, -1, True):
            with self.assertRaises(HistoryError):
                await self.create(queue_size=size)
        with self.assertRaises(HistoryError):
            await self.create(config=replace(self.config, proxy_ids=()))
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_loopback_transport_retry_and_observation_persist_incrementally(self):
        calls = 0
        async def serve(reader, writer):
            nonlocal calls
            try:
                await reader.readuntil(b"\r\n\r\n")
                calls += 1
                body = b"unavailable" if calls == 1 else b"203.0.113.22"
                status = b"503 Unavailable" if calls == 1 else b"200 OK"
                writer.write(b"HTTP/1.1 " + status + b"\r\nContent-Length: " + str(len(body)).encode()
                             + b"\r\nConnection: close\r\n\r\n" + body)
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        async with server:
            port = server.sockets[0].getsockname()[1]
            private = f"http://demo:synthetic-password@127.0.0.1:{port}"
            loaded = await load_pool(PoolConfig(pool_id="loopback", sources=(
                SourceConfig(source_id="input", kind="stdin", location="-"),)), stdin=io.StringIO(private))
            settings = TransportSettings(retries=1, retry_backoff=0)
            target = (Endpoint("http://echo.example.com/ip?token=synthetic-token"),)
            config = RunConfig(run_id="loopback", proxy_ids=(loaded.snapshot.proxies[0].proxy_id,),
                               endpoints=(target[0].origin,))
            owner = await RunHistory.create(self.root, config, loaded.snapshot, settings=settings, endpoints=target)
            async with owner, Transport(private, settings) as transport:
                probe = Probe(run_id=config.run_id, probe_id="probe-1", proxy_id=transport.proxy.proxy_id,
                              endpoint=target[0].origin, endpoint_id=target[0].endpoint_id)
                async for result in transport.probe(probe, target):
                    await owner.append(result)
                    self.assertEqual(rebuild_summary(owner.directory).summary.actual_attempts, calls)
            rebuilt = rebuild_summary(owner.directory)
            self.assertEqual((calls, rebuilt.summary.actual_attempts, rebuilt.summary.failed_attempts,
                              rebuilt.summary.unique_egress_ips), (2, 2, 1, 1))


if __name__ == "__main__":
    unittest.main()
