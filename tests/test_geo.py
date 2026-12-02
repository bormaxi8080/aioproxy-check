"""Offline cache migration, provider controls and measurement isolation."""

import asyncio
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aioproxycheck import geo
from aioproxycheck.geo import GeoCache, GeoEnricher, GeoLookupError, GeoSettings


NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "cache.json"

    def test_migrate_dict_and_concatenated_records_without_inventing_age(self):
        self.path.write_text('{"192.0.2.1":"us", "192.0.2.2":"N/A"}\n'
                             '{"ip":"2001:db8:0::1","country":"gb"}')
        cache = GeoCache.load(self.path)
        self.assertEqual(set(cache.entries), {"192.0.2.1", "2001:db8::1"})
        self.assertFalse(cache.negative)
        self.assertEqual(cache.entries["192.0.2.1"], dict(country="US", looked_up_at=None))
        self.assertIsNone(cache.fresh("192.0.2.1", NOW, GeoSettings()))
        cache.save()
        migrated = GeoCache.load(self.path)
        self.assertEqual(migrated.entries, cache.entries)
        self.assertFalse(migrated.issues)
        self.assertEqual(json.loads(self.path.read_text())["record_type"], "geo_cache")

    def test_expiry_boundary_future_and_unknown_are_stale(self):
        cache = GeoCache()
        cache.entries["192.0.2.1"] = dict(country="US", looked_up_at=NOW.isoformat())
        settings = GeoSettings(ttl_seconds=10, negative_ttl_seconds=2)
        self.assertEqual(cache.fresh("192.0.2.1", NOW+timedelta(seconds=9), settings), "US")
        for when in (NOW+timedelta(seconds=10), NOW-timedelta(seconds=1)):
            self.assertIsNone(cache.fresh("192.0.2.1", when, settings))
        self.assertIsNone(cache.fresh("192.0.2.1", NOW, GeoSettings(ttl_seconds=0)))
        cache.negative["192.0.2.2"] = dict(looked_up_at=NOW.isoformat())
        self.assertEqual(cache.fresh("192.0.2.2", NOW, settings), "N/A")
        self.assertIsNone(cache.fresh("192.0.2.2", NOW+timedelta(seconds=2), settings))

    def test_replace_failure_preserves_original_and_cleans_temporary(self):
        self.path.write_text('{"192.0.2.1":"US"}')
        original = self.path.read_bytes()
        cache = GeoCache.load(self.path)
        cache.entries["192.0.2.2"] = dict(country="GB", looked_up_at=NOW.isoformat())
        with patch.object(geo.os, "replace", side_effect=OSError("synthetic disk failure")):
            with self.assertRaises(OSError):
                cache.save()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_truncated_or_unknown_schema_never_overwritten(self):
        for tail in ('{"ip":', '{"schema_version":2}'):
            self.path.write_text('{"192.0.2.1":"US"}\n'+tail)
            original = self.path.read_bytes()
            cache = GeoCache.load(self.path)
            self.assertEqual(cache.entries["192.0.2.1"]["country"], "US")
            self.assertEqual(cache.issues, ["invalid_cache_record"])
            with self.assertRaises(OSError):
                cache.save()
            self.assertEqual(self.path.read_bytes(), original)

    def test_invalid_country_ip_and_timestamp_rejected(self):
        for entry in (dict(ip="not-an-ip", country="US", looked_up_at=None),
                      dict(ip="192.0.2.1", country="private-token", looked_up_at=None),
                      dict(ip="192.0.2.1", country="US", looked_up_at="2026-12-03")):
            self.path.write_text(json.dumps(dict(schema_version=1, record_type="geo_cache",
                                                entries=[entry], negative=[])))
            cache = GeoCache.load(self.path)
            self.assertFalse(cache.entries)
            self.assertEqual(cache.issues, ["invalid_cache_record"])

    def test_invalid_settings_fail_before_session(self):
        for settings in (dict(rps=float("nan")), dict(ttl_seconds=-1), dict(concurrency=0),
                         dict(retries=True), dict(negative_ttl_seconds=float("inf")), dict(timeout_seconds=0)):
            with self.assertRaises(ValueError):
                GeoSettings(**settings)


class EnrichmentTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_ip_and_canonical_ipv6_single_inflight(self):
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def lookup(ip):
            calls.append(ip)
            entered.set()
            await release.wait()
            return "gb"

        async with GeoEnricher(lookup=lookup) as service:
            tasks = [asyncio.create_task(service.resolve(ip)) for ip in
                     ["2001:db8::1", "2001:db8:0::1", "2001:0db8::1"]]
            await entered.wait()
            await asyncio.sleep(0)
            self.assertEqual(calls, ["2001:db8::1"])
            release.set()
            self.assertEqual(await asyncio.gather(*tasks), ["GB"]*3)
            self.assertEqual(service.cache.entries["2001:db8::1"]["country"], "GB")

    async def test_cancel_one_waiter_does_not_cancel_shared_lookup(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def lookup(ip):
            entered.set()
            await release.wait()
            return "US"

        async with GeoEnricher(lookup=lookup) as service:
            first = asyncio.create_task(service.resolve("192.0.2.1"))
            await entered.wait()
            second = asyncio.create_task(service.resolve("192.0.2.1"))
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            release.set()
            self.assertEqual(await second, "US")

    async def test_negative_ttl_separate_and_failed_refresh_preserves_positive(self):
        cache = GeoCache()
        old = dict(country="US", looked_up_at=(NOW-timedelta(days=31)).isoformat())
        cache.entries["192.0.2.1"] = old.copy()
        clock = [NOW]
        lookup = AsyncMock(side_effect=RuntimeError("synthetic-private-token"))
        settings = GeoSettings(retries=0, rps=0, negative_ttl_seconds=5)
        async with GeoEnricher(cache, settings, lookup=lookup, now=lambda:clock[0]) as service:
            self.assertEqual(await service.resolve("192.0.2.1"), "N/A")
            self.assertEqual(cache.entries["192.0.2.1"], old)
            self.assertEqual(await service.resolve("192.0.2.1"), "N/A")
            self.assertEqual(lookup.await_count, 1)
            clock[0] += timedelta(seconds=5)
            lookup.side_effect = None
            lookup.return_value = "GB"
            self.assertEqual(await service.resolve("192.0.2.1"), "GB")
            self.assertEqual(lookup.await_count, 2)
            self.assertNotIn("192.0.2.1", cache.negative)

    async def test_negative_cache_disabled(self):
        lookup = AsyncMock(side_effect=GeoLookupError(retryable=False))
        async with GeoEnricher(settings=GeoSettings(negative_ttl_seconds=0, rps=0), lookup=lookup) as service:
            for _ in range(2):
                self.assertEqual(await service.resolve("192.0.2.1"), "N/A")
            self.assertEqual(lookup.await_count, 2)
            self.assertFalse(service.cache.negative)

    async def test_rps_applies_to_retries_and_retry_after(self):
        clock, calls = [0], []

        async def sleep(delay):
            clock[0] += delay
            await asyncio.sleep(0)

        async def lookup(ip):
            calls.append(clock[0])
            if len(calls) == 1:
                raise GeoLookupError(retry_after=3)
            return "US"

        settings = GeoSettings(concurrency=1, rps=2, retries=1, retry_backoff=0)
        async with GeoEnricher(settings=settings, lookup=lookup, monotonic=lambda:clock[0], sleep=sleep) as service:
            self.assertEqual(await service.enrich(["192.0.2.1", "192.0.2.2"]),
                             {"192.0.2.1":"US", "192.0.2.2":"US"})
        self.assertEqual(calls, [0, 3, 3.5])

    async def test_concurrency_and_streamed_input_are_bounded(self):
        release, saturated = asyncio.Event(), asyncio.Event()
        active, peak, consumed = 0, 0, 0

        def ips():
            nonlocal consumed
            for i in range(1, 101):
                consumed += 1
                yield f"192.0.2.{i}"

        async def lookup(ip):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            if active == 3:
                saturated.set()
            await release.wait()
            active -= 1
            return "US"

        async with GeoEnricher(settings=GeoSettings(concurrency=3, rps=0), lookup=lookup) as service:
            task = asyncio.create_task(service.enrich(ips()))
            await saturated.wait()
            self.assertEqual(consumed, 3)
            self.assertEqual(len(service._pending), 3)
            release.set()
            self.assertEqual(len(await task), 100)
        self.assertEqual(peak, 3)

    async def test_success_persisted_before_other_lookup_interruption(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            cache = GeoCache(path)
            entered = asyncio.Event()

            async def lookup(ip):
                if ip.endswith("2"):
                    entered.set()
                    await asyncio.Event().wait()
                return "US"

            async with GeoEnricher(cache, GeoSettings(rps=0), lookup=lookup) as service:
                await service.resolve("192.0.2.1")
                task = asyncio.create_task(service.resolve("192.0.2.2"))
                await entered.wait()
            with self.assertRaises(asyncio.CancelledError):
                await task
            reloaded = GeoCache.load(path)
            self.assertEqual(reloaded.entries["192.0.2.1"]["country"], "US")
            self.assertNotIn("192.0.2.2", reloaded.entries)
            self.assertFalse(list(path.parent.glob(".geo-*")))

    async def test_cache_write_failure_does_not_fail_enrichment(self):
        cache = GeoCache()
        with patch.object(cache, "save", side_effect=OSError("synthetic-private-token")):
            async with GeoEnricher(cache, lookup=AsyncMock(return_value="US")) as service:
                self.assertEqual(await service.resolve("192.0.2.1"), "US")
                self.assertEqual(service.cache_write_failures, 1)

    async def test_positive_ttl_hit_skips_provider_and_timestamp_refreshes_when_stale(self):
        cache = GeoCache()
        cache.entries["192.0.2.1"] = dict(country="US", looked_up_at=NOW.isoformat())
        clock = [NOW]
        lookup = AsyncMock(return_value="GB")
        async with GeoEnricher(cache, GeoSettings(ttl_seconds=10), lookup=lookup, now=lambda:clock[0]) as service:
            self.assertEqual(await service.resolve("192.0.2.1"), "US")
            lookup.assert_not_called()
            clock[0] += timedelta(seconds=10)
            self.assertEqual(await service.resolve("192.0.2.1"), "GB")
            self.assertEqual(cache.entries["192.0.2.1"]["looked_up_at"], "2026-12-03T00:00:10Z")


class HttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_rate_limit_retry_tls_and_bounded_payload(self):
        class Content:
            def __init__(self, body):
                self.body = body

            async def iter_chunked(self, size):
                for start in range(0, len(self.body), size):
                    yield self.body[start:start+size]

        class Response:
            def __init__(self, status, body=b"", headers=None):
                self.status, self.content, self.headers = status, Content(body), headers or {}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                pass

        responses = [Response(429, headers={"Retry-After":"2"}),
                     Response(200, b'{"country_code":"us"}'),
                     Response(403), Response(200, b"x"*65537),
                     Response(200, b'{"country_code":"private-token"}'),
                     Response(200, b'{"success":false,"country_code":"US"}')]
        clock, calls = [0], []

        async def sleep(delay):
            clock[0] += delay

        class Session:
            def get(self, url, **kwargs):
                calls.append((url, kwargs))
                return responses.pop(0)

        async with GeoEnricher(settings=GeoSettings(rps=0, retries=1, retry_backoff=0),
                               lookup=AsyncMock(), monotonic=lambda:clock[0], sleep=sleep) as service:
            service._lookup = None
            # Explicit stand-in session: no DNS or public API is used.
            session = Session()
            with patch.object(service, "_session", session):
                self.assertEqual(await service.resolve("192.0.2.1"), "US")
                self.assertEqual(clock[0], 2)
                self.assertEqual(await service.resolve("192.0.2.2"), "N/A")
                self.assertEqual(len(calls), 3)  # 403 is not retried.
                self.assertEqual(await service.resolve("192.0.2.3"), "N/A")
                # Invalid country and explicit provider failure are safe negatives.
                service.settings = GeoSettings(rps=0, retries=0)
                self.assertEqual(await service.resolve("192.0.2.4"), "N/A")
                self.assertEqual(await service.resolve("192.0.2.5"), "N/A")
            self.assertTrue(all(options == dict(ssl=True, allow_redirects=False) for _, options in calls))
            self.assertTrue(all(url.startswith("https://ipwho.is/192.0.2.") for url, _ in calls))

    async def test_session_disables_environment_proxies_and_has_timeout(self):
        session = SimpleNamespace(close=AsyncMock())
        with patch.object(geo.aiohttp, "ClientSession", return_value=session) as factory:
            async with GeoEnricher():
                pass
        self.assertFalse(factory.call_args.kwargs["trust_env"])
        self.assertEqual(factory.call_args.kwargs["timeout"].total, 5)
        session.close.assert_awaited_once()
        # The mock did not own the real connector created for it.
        await factory.call_args.kwargs["connector"].close()


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_all_sweeps_finish_before_slow_failing_geo(self):
        from aioproxycheck import legacy_check
        from aioproxycheck.sources import PoolConfig, SourceConfig, load_pool
        loaded = await load_pool(PoolConfig(pool_id="synthetic", sources=(
            SourceConfig(source_id="input", kind="stdin", location="-"),)),
            stdin=io.StringIO("http://example.com:8000\nhttp://example.com:8001"))
        with patch("sys.argv", ["check_proxies", "--iterations", "3"]):
            args = legacy_check.parse_args()
        with tempfile.TemporaryDirectory() as directory:
            args.geo_cache_file = str(Path(directory) / "cache.json")
            paths = {name:str(Path(directory)/name) for name in
                     ("OK_PROXIES_FILE", "OK_PROXIES_WITH_IP_FILE", "BAD_PROXIES_FILE")}
            proxy_calls = []
            entered, release = asyncio.Event(), asyncio.Event()

            async def check(proxy, *unused):
                proxy_calls.append(proxy)
                return dict(proxy=legacy_check.public_proxy(proxy), status=True, message={"ip":"192.0.2.1"})

            async def lookup(ip):
                self.assertEqual(len(proxy_calls), 6)
                entered.set()
                await release.wait()
                raise GeoLookupError(retryable=False)

            def service(cache, settings):
                return GeoEnricher(cache, settings, lookup=lookup)

            with patch.object(legacy_check, "parse_args", return_value=args), \
                 patch.object(legacy_check, "load_cli_pool", AsyncMock(return_value=loaded)), \
                 patch.object(legacy_check, "configure_logging"), \
                 patch.object(legacy_check, "check_proxy", side_effect=check), \
                 patch.object(legacy_check, "GeoEnricher", side_effect=service), \
                 patch.multiple(legacy_check, **paths):
                task = asyncio.create_task(legacy_check.main())
                await asyncio.wait_for(entered.wait(), 5)
                self.assertEqual(len(proxy_calls), 6)
                release.set()
                await task
            self.assertEqual(len(Path(paths["OK_PROXIES_FILE"]).read_text().splitlines()), 2)
            self.assertEqual(Path(paths["BAD_PROXIES_FILE"]).read_text(), "")
            self.assertIn("192.0.2.1 (N/A)", Path(paths["OK_PROXIES_WITH_IP_FILE"]).read_text())
            text = Path(args.geo_cache_file).read_text()
            self.assertNotIn("Geo lookup failed", text)

    async def test_completed_journal_enriches_offline_without_rewriting_history(self):
        from datetime import datetime, timezone
        import os
        import subprocess
        import sys
        from aioproxycheck.contracts import Attempt, Observation, RunConfig
        from aioproxycheck.history import RunHistory
        from aioproxycheck.sources import PoolConfig, SourceConfig, load_pool
        from aioproxycheck.transport import AttemptResult, Endpoint, TransportSettings
        loaded = await load_pool(PoolConfig(pool_id="synthetic", sources=(
            SourceConfig(source_id="input", kind="stdin", location="-"),)),
            stdin=io.StringIO("http://example.com:8000"))
        proxy_id = loaded.snapshot.proxies[0].proxy_id
        with tempfile.TemporaryDirectory() as directory:
            config = RunConfig(run_id="run-geo", proxy_ids=(proxy_id,), endpoints=("https://echo.example.com",))
            async with await RunHistory.create(directory, config, loaded.snapshot,
                                               settings=TransportSettings(), endpoints=(Endpoint("https://echo.example.com"),)) as history:
                effective = history.manifest.config
                proxy = loaded.snapshot.proxies[0]
                attempt = Attempt(run_id=config.run_id, attempt_id="attempt-test", probe_id="probe-test",
                                  proxy_id=proxy_id, endpoint="https://echo.example.com", attempt_number=1,
                                  started_at=datetime.now(timezone.utc), duration_seconds=0, success=True,
                                  endpoint_id=Endpoint("https://echo.example.com").endpoint_id,
                                  engine=effective.engine, engine_version=effective.engine_version,
                                  ip_family=effective.ip_family, connection_policy=effective.connection_policy,
                                  protocol=proxy.protocol, dns_mode=proxy.dns_mode)
                await history.append(AttemptResult(attempt, Observation(run_id=config.run_id,
                                     attempt_id=attempt.attempt_id, proxy_id=proxy_id, egress_ip="192.0.2.1"), False, 0))
            before = {p.name:p.read_bytes() for p in history.directory.iterdir() if p.is_file()}
            path = Path(directory) / "cache.json"
            cache = GeoCache(path)
            cache.entries["192.0.2.1"] = dict(country="US", looked_up_at=datetime.now(timezone.utc).isoformat())
            cache.save()
            guard = Path(directory) / "guard"
            guard.mkdir()
            (guard/"sitecustomize.py").write_text("import socket\ndef forbidden(*a, **k): raise AssertionError('network forbidden')\nsocket.socket.connect=forbidden\nsocket.getaddrinfo=forbidden\n")
            env = dict(os.environ, PYTHONPATH=str(guard), PYTHONDONTWRITEBYTECODE="1")
            result = await asyncio.to_thread(subprocess.run,
                [sys.executable, "-B", "-m", "aioproxycheck", "enrich", str(history.directory),
                 "--geo-cache-file", str(path)], cwd=directory, env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["countries"], {"192.0.2.1":"US"})
            self.assertEqual(report["lookup_failures"], 0)
            self.assertEqual(before, {p.name:p.read_bytes() for p in history.directory.iterdir() if p.is_file()})
