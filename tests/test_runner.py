"""Offline discovery acceptance with real iterator policy and virtual clocks."""

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import aiohttp

from aioproxycheck.contracts import Attempt, ContractError, Observation, RunConfig
from aioproxycheck.history import RunHistory, RunManifest, rebuild_summary
from aioproxycheck.runner import DiscoverySettings, discover, preview
from aioproxycheck.sources import PoolConfig, SourceConfig, load_pool
from aioproxycheck.transport import AttemptResult, Endpoint, Transport, TransportSettings
from test_transport import FakeProxy


class Clock:
    def __init__(self):
        self.now = 0

    def monotonic(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds
        await asyncio.sleep(0)


class Sink:
    def __init__(self):
        self.manifest = SimpleNamespace(run_id="run-test")
        self.results = []

    async def append(self, result):
        self.results.append(result)


async def pool(count=1):
    return await load_pool(PoolConfig(pool_id="synthetic", sources=(
        SourceConfig(source_id="input", kind="stdin", location="-"),)),
        stdin=io.StringIO("\n".join(f"http://example.test:{8000+i}" for i in range(count))))


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock, self.sink, self.calls = Clock(), Sink(), []
        self.endpoints = (Endpoint("https://echo.example.com/ip?key=synthetic-private"),
                          Endpoint("https://other.example.com/ip"))
        self.settings = TransportSettings(retries=1, retry_backoff=0)
        self.active = self.peak = 0
        owner = self

        class FakeTransport(Transport):
            async def __aenter__(self):
                self._session = object()
                return self

            async def __aexit__(self, *exc):
                self._closed = True

            async def _request(self, probe, endpoint, number, retry_number):
                owner.active += 1
                owner.peak = max(owner.peak, owner.active)
                owner.calls.append((self.proxy.gateway_port, owner.clock.now, endpoint.endpoint_id, retry_number))
                try:
                    await asyncio.sleep(0)
                    ip = owner.response(self, endpoint, len(owner.calls))
                    attempt = Attempt(
                        run_id=probe.run_id, probe_id=probe.probe_id, attempt_id="attempt-"+uuid4().hex,
                        proxy_id=self.proxy.proxy_id, endpoint=endpoint.origin, endpoint_id=endpoint.endpoint_id,
                        attempt_number=number, started_at=datetime.now(timezone.utc), duration_seconds=0,
                        success=ip is not None, http_status=200 if ip else 503,
                        error_stage=None if ip else "http", engine="aiohttp", engine_version=aiohttp.__version__,
                        protocol=self.proxy.protocol, dns_mode=self.proxy.dns_mode,
                        ip_family=self.settings.ip_family, connection_policy=self.settings.connection_policy)
                    observation = Observation(run_id=probe.run_id, attempt_id=attempt.attempt_id,
                                              proxy_id=self.proxy.proxy_id, egress_ip=ip) if ip else None
                    return AttemptResult(attempt, observation, ip is None, retry_number)
                finally:
                    owner.active -= 1

        self.factory = FakeTransport
        self.response = lambda transport, endpoint, number: "192.0.2.1"

    async def run_discovery(self, schedule, *, count=1, strategy="alternate", sink=None):
        return await discover(await pool(count), schedule, self.settings, self.endpoints,
                              sink or self.sink, strategy=strategy, clock=self.clock,
                              transport_factory=self.factory)

    async def test_hundred_fresh_connections_inside_one_rotation_window(self):
        self.response = lambda t, e, n: f"192.0.2.{1+int(self.clock.now//600)}"
        result = await self.run_discovery(DiscoverySettings(rounds=100, max_requests=200,
                                          rps=100, expected_rotation_seconds=600, rotation_behavior="time"))
        self.assertEqual(result["actual_attempts"], 100)
        self.assertEqual(result["unique_egress_ips"], 1)
        self.assertEqual(result["full_observation_windows"], 1)
        self.assertIsNone(result["independent_assignments"])
        self.assertEqual(result["stop_reason"], "rounds")

    async def test_timed_ten_minute_rotations_use_distinct_full_windows(self):
        self.response = lambda t, e, n: f"192.0.2.{1+int(self.clock.now//600)}"
        result = await self.run_discovery(DiscoverySettings(
            profile="timed", rounds=None, duration_seconds=1300, interval_seconds=30,
            full_sweep_interval_seconds=60, expected_rotation_seconds=600, rotation_behavior="time"))
        self.assertEqual(result["unique_egress_ips"], 3)
        self.assertEqual(result["full_observation_windows"], 3)
        self.assertEqual(result["stop_reason"], "duration")
        self.assertEqual(result["elapsed_seconds"], 1300)

    async def test_request_rotation_verification_retains_disagreement(self):
        self.response = lambda t, e, n: f"192.0.2.{n}"
        result = await self.run_discovery(DiscoverySettings(rounds=3, rotation_behavior="connection"), strategy="verify")
        self.assertEqual(result["unique_egress_ips"], 6)
        self.assertEqual(len({r.attempt.probe_id for r in self.sink.results}), 3)
        self.assertEqual(result["actual_attempts"], 6)

    async def test_alternate_stops_after_success_and_falls_back_after_retries(self):
        result = await self.run_discovery(DiscoverySettings())
        self.assertEqual(result["actual_attempts"], 1)
        self.response = lambda t, e, n: None if e == self.endpoints[0] else "2001:db8::1"
        self.calls.clear()
        result = await self.run_discovery(DiscoverySettings())
        self.assertEqual(result["actual_attempts"], 3)
        self.assertEqual([c[3] for c in self.calls], [0, 1, 0])

    async def test_global_budget_includes_pilot_retries_and_all_endpoints(self):
        self.response = lambda t, e, n: None
        result = await self.run_discovery(DiscoverySettings(
            rounds=20, pilot_rounds=1, max_requests=5, concurrency=2), count=3, strategy="verify")
        self.assertEqual(result["actual_attempts"], 5)
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(result["stop_reason"], "max_requests")
        self.assertEqual(result["full_sweeps_started"], 0)
        self.assertEqual([c[0] for c in self.calls[:3]], [8000, 8001, 8002])

    async def test_budget_can_end_between_verification_endpoints(self):
        result = await self.run_discovery(DiscoverySettings(max_requests=1), strategy="verify")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(result["stop_reason"], "max_requests")

    async def test_bounded_concurrency_and_fair_retry_turns(self):
        self.response = lambda t, e, n: None
        result = await self.run_discovery(DiscoverySettings(concurrency=2, rps=10000), count=5)
        self.assertLessEqual(self.peak, 2)
        self.assertEqual([c[0] for c in self.calls[:5]], list(range(8000, 8005)))
        self.assertEqual(result["per_entry_attempts"], [4]*5)

    async def test_rps_covers_retries_and_secondary_endpoints(self):
        self.response = lambda t, e, n: None
        await self.run_discovery(DiscoverySettings(rps=2, concurrency=1), count=2, strategy="verify")
        self.assertTrue(all(b[1]-a[1] >= .5 for a,b in zip(self.calls, self.calls[1:])))

    async def test_deadline_does_not_admit_a_waiting_retry(self):
        self.response = lambda t, e, n: None
        result = await self.run_discovery(DiscoverySettings(duration_seconds=.25, rps=1))
        self.assertEqual(result["actual_attempts"], 1)
        self.assertEqual(result["stop_reason"], "duration")
        self.assertEqual(self.clock.now, .25)

    async def test_sentinels_never_replace_periodic_full_sweeps(self):
        self.response = lambda t, e, n: f"192.0.2.{1+int(self.clock.now//60)}"
        result = await self.run_discovery(DiscoverySettings(
            profile="timed", rounds=None, duration_seconds=125, sentinel_count=1,
            interval_seconds=10, full_sweep_interval_seconds=60, rps=1000), count=3)
        times = [c[1] for c in self.calls if c[0] == 8002]
        self.assertEqual(len(times), 3)
        self.assertAlmostEqual(times[1]-times[0], 60)
        self.assertEqual(result["full_sweeps_started"], 3)
        self.assertGreater(result["sentinel_sweeps"], 0)
        self.assertGreater(result["per_entry_attempts"][0], result["per_entry_attempts"][1])

    async def test_no_growth_requires_minimum_time_and_full_rotation_windows(self):
        result = await self.run_discovery(DiscoverySettings(
            profile="timed", rounds=None, duration_seconds=2000, full_sweep_interval_seconds=60,
            expected_rotation_seconds=600, no_growth_sweeps=1, min_duration_seconds=700,
            min_full_windows=3))
        self.assertEqual(result["stop_reason"], "no_growth")
        self.assertGreaterEqual(result["elapsed_seconds"], 1800)
        self.assertGreaterEqual(result["full_observation_windows"], 3)
        self.assertEqual(result["elapsed_observation_windows"], 3)

    async def test_failed_sweeps_cannot_support_no_growth(self):
        self.response = lambda t, e, n: None
        result = await self.run_discovery(DiscoverySettings(
            profile="timed", rounds=None, duration_seconds=200, full_sweep_interval_seconds=30,
            no_growth_sweeps=1, min_duration_seconds=1))
        self.assertEqual(result["stop_reason"], "duration")
        self.assertEqual(result["full_observation_windows"], 0)

    async def test_full_sweep_between_sentinel_ticks_keeps_next_sentinel_due(self):
        await self.run_discovery(DiscoverySettings(
            profile="timed", rounds=None, duration_seconds=95, sentinel_count=1,
            interval_seconds=30, full_sweep_interval_seconds=50, rps=1000), count=2)
        first = [round(c[1]) for c in self.calls if c[0] == 8000]
        second = [round(c[1]) for c in self.calls if c[0] == 8001]
        self.assertEqual(first, [0, 30, 50, 60, 90])
        self.assertEqual(second, [0, 50])

    async def test_sentinel_growth_is_included_in_next_full_no_growth_decision(self):
        self.response = lambda t, e, n: "192.0.2.2" if 25 <= self.clock.now < 35 else "192.0.2.1"
        result = await self.run_discovery(DiscoverySettings(
            profile="timed", rounds=None, duration_seconds=130, sentinel_count=1,
            interval_seconds=10, full_sweep_interval_seconds=60,
            no_growth_sweeps=1, min_duration_seconds=1, rps=1000), count=2)
        self.assertEqual(result["stop_reason"], "no_growth")
        self.assertGreaterEqual(result["elapsed_seconds"], 120)

    async def test_slow_sweeps_skip_missed_ticks_without_catchup_bursts(self):
        def response(t, e, n):
            self.clock.now += 25
            return "192.0.2.1"
        self.response = response
        result = await self.run_discovery(DiscoverySettings(
            profile="timed", rounds=None, duration_seconds=100,
            interval_seconds=1, full_sweep_interval_seconds=10))
        self.assertEqual([c[1] for c in self.calls], [0, 30, 60, 90])
        self.assertEqual(result["stop_reason"], "duration")
        self.assertEqual(result["actual_attempts"], 4)
        self.assertEqual(result["elapsed_seconds"], 115)  # Drain the admitted call.

    async def test_preview_is_pure_safe_and_retains_session_semantics(self):
        loaded = await pool()
        schedule = DiscoverySettings(rotation_behavior="session", session_label="configured-sticky")
        with patch("socket.getaddrinfo", side_effect=AssertionError("network")):
            plan = preview(loaded, schedule, self.settings, self.endpoints)
        self.assertEqual(plan["schedule"]["rotation_behavior"], "session")
        self.assertEqual(plan["connection_policy"], "fresh")
        self.assertNotIn("synthetic-private", json.dumps(plan))
        self.assertEqual(self.calls, [])

    async def test_manifest_schedule_fingerprint_and_durable_stop_reason(self):
        loaded = await pool()
        config = RunConfig(run_id="run-test", proxy_ids=tuple(p.proxy_id for p in loaded.snapshot.proxies),
                           endpoints=tuple(e.origin for e in self.endpoints), max_requests=3, concurrency=1)
        schedule = DiscoverySettings(rounds=2, max_requests=3, concurrency=1)
        with tempfile.TemporaryDirectory() as directory:
            async with await RunHistory.create(directory, config, loaded.snapshot, settings=self.settings,
                                               endpoints=self.endpoints, discovery=schedule) as history:
                result = await self.run_discovery(schedule, sink=history)
                rebuilt = await history.close(stop_reason=result["stop_reason"])
            self.assertEqual(rebuilt.summary.actual_attempts, 2)
            self.assertEqual(rebuilt.summary.stop_reason, "rounds")
            self.assertEqual(rebuild_summary(history.directory).summary, rebuilt.summary)
            manifest = RunManifest.from_json((history.directory / "manifest.json").read_text())
            self.assertEqual(manifest.discovery, schedule)
            with self.assertRaises(ContractError):
                replace(manifest, discovery=replace(schedule, rps=20))
            self.assertNotIn("synthetic-private", "".join(p.read_text() for p in history.directory.iterdir()))

    async def test_completed_attempt_backpressure_precedes_more_work(self):
        class FailedSink(Sink):
            async def append(self, result):
                raise OSError("synthetic disk failure")
        with self.assertRaises(ExceptionGroup):
            await self.run_discovery(DiscoverySettings(concurrency=1, rounds=4), sink=FailedSink())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.active, 0)


class ConfigurationTests(unittest.TestCase):
    def test_invalid_settings(self):
        for kwargs in (dict(profile="timed"), dict(rounds=0), dict(rps=0), dict(rps=float("nan")),
                       dict(duration_seconds=float("inf")), dict(concurrency=True), dict(max_requests=0),
                       dict(interval_seconds=0), dict(expected_rotation_seconds=-1),
                       dict(no_growth_sweeps=1), dict(min_full_windows=1), dict(rotation_behavior="session")):
            with self.subTest(kwargs=kwargs), self.assertRaises(ContractError):
                DiscoverySettings(**kwargs)

    def test_cli_preview_help_and_configuration_are_offline_and_safe(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pool.txt").write_text("http://demo:synthetic-password@example.com:8000\n")
            (root / "sitecustomize.py").write_text(
                "import socket\ndef forbidden(*a, **k): raise AssertionError('network')\n"
                "socket.getaddrinfo=forbidden\nsocket.socket.connect=forbidden\n")
            env = dict(os.environ, PYTHONPATH=str(root), PYTHONDONTWRITEBYTECODE="1")
            base = [sys.executable, "-B", "-m", "aioproxycheck", "discover"]
            for args, code in ((["--help"], 0),
                               (["pool.txt", "--endpoint", "https://echo.example.com/private?token=synthetic-token",
                                 "--max-requests", "10", "--plan"], 0),
                               (["--endpoint", "synthetic-password", "--max-requests", "secret-token"], 2)):
                before = {p.name:p.read_bytes() for p in root.iterdir()}
                result = subprocess.run(base+args, cwd=root, env=env, text=True, capture_output=True, timeout=15)
                self.assertEqual(result.returncode, code, result.stderr)
                for secret in ("synthetic-password", "synthetic-token", "secret-token"):
                    self.assertNotIn(secret, result.stdout+result.stderr)
                self.assertEqual(before, {p.name:p.read_bytes() for p in root.iterdir()})


class LoopbackDiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_installed_cli_real_proxy_retries_verification_and_durable_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            responses = [(503, b"try later"), (200, b"192.0.2.1"), (200, b"2001:db8::2")]
            async with FakeProxy(responses=responses) as proxy:
                (root / "pool.txt").write_text(proxy.url+"\n")
                process = await asyncio.create_subprocess_exec(
                    str(Path(sys.executable).parent / "aioproxy"), "discover", "pool.txt",
                    "--endpoint", "http://echo.example.com/ip?token=synthetic-token",
                    "--endpoint", "http://second.example.com/ip", "--endpoint-strategy", "verify",
                    "--max-requests", "3", "--rounds", "5", "--rps", "1000",
                    "--retry-backoff", "0", "--history-root", "runs", cwd=root,
                    env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=15)
                self.assertEqual(process.returncode, 0, stderr.decode())
                self.assertEqual(len(proxy.requests), 3)
                self.assertEqual(proxy.accepts, 3)
            report = json.loads(stdout)
            self.assertEqual(report["summary"]["actual_attempts"], 3)
            self.assertEqual(report["summary"]["failed_attempts"], 1)
            self.assertEqual(report["summary"]["unique_egress_ips"], 2)
            self.assertEqual(report["summary"]["stop_reason"], "max_requests")
            run = root / "runs" / report["run_id"]
            rebuilt = rebuild_summary(run)
            self.assertEqual(rebuilt.issues, ())
            self.assertEqual(rebuilt.summary.to_dict(), report["summary"])
            public = stdout.decode()+stderr.decode()+"".join(p.read_text() for p in run.iterdir())
            self.assertNotIn("synthetic-password", public)
            self.assertNotIn("synthetic-token", public)
