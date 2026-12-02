"""Offline domain URL, response criteria, bounded streaming and interruption tests."""

import asyncio
from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
import tracemalloc
import unittest
from unittest.mock import patch

from aioproxycheck.domains import (DomainCriteria, DomainSelection, DomainTransport,
                                  normalize_target, run_domain_checks, select_targets)
from aioproxycheck.transport import TransportSettings
import test_transport as wire

FakeProxy = wire.FakeProxy


class TargetTests(unittest.TestCase):
    def test_normalizes_preserving_scheme_path_and_query(self):
        for raw, expected in [('EXAMPLE.com', 'https://example.com'),
                              ('example.com/a?next=https://example.org',
                               'https://example.com/a?next=https://example.org'),
                              ('https://EXAMPLE.com/a?x=1', 'https://example.com/a?x=1'),
                              ('http://example.com:8080/a%20b', 'http://example.com:8080/a%20b'),
                              ('[2001:db8::1]:443/a', 'https://[2001:db8::1]:443/a'),
                              ('https://bücher.example/a', 'https://xn--bcher-kva.example/a')]:
            with self.subTest(raw=raw):
                self.assertEqual(normalize_target(raw), expected)
                self.assertEqual(normalize_target(expected), expected)
        for value in ['', 'https://https://example.com', 'ftp://example.com',
                      'https://demo:secret@example.com', 'https://example.com:99999',
                      'https://example.com/a#fragment', 'example.com/white space', 'example.com\\evil']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_target(value)

    def test_seed_and_selected_safe_identities_are_reproducible(self):
        targets = [f'https://target-{n}.example/path?key=synthetic-target-secret' for n in range(50)]
        a, b = [select_targets(targets, '7', seed=123) for _ in range(2)]
        self.assertEqual(a, b)
        self.assertEqual(len(a.targets), 7)
        self.assertEqual(a.metadata()['seed'], 123)
        self.assertEqual(len(a.metadata()['selected_targets']), 7)
        self.assertNotIn('synthetic-target-secret', json.dumps(a.metadata()) + repr(a))
        for count in ['0', '-1', 'bad']:
            with self.assertRaises(ValueError):
                select_targets(targets, count)


class DomainTests(unittest.IsolatedAsyncioTestCase):
    async def test_status_reachability_and_content_are_separate(self):
        for status in [200, 302, 403, 407, 429, 503]:
            async with FakeProxy(responses=[(status, b'expected content')]) as proxy:
                async with DomainTransport(proxy.url) as transport:
                    result = await transport.diagnose('http://target.example/path?key=secret',
                                                      DomainCriteria(contains=b'expected'))
                self.assertEqual(len(proxy.requests), 1)
            self.assertEqual(result['status_code'], status)
            self.assertEqual(result['status'], status == 200)
            self.assertEqual(result['expected_response'], status == 200)
            self.assertEqual(result['connection_reachable'], None if status == 407 else True)
            self.assertIsNone(result['tls_verified'])
            self.assertNotIn('secret', json.dumps(result))
        async with FakeProxy(responses=[(200, b'wrong content')]) as proxy:
            async with DomainTransport(proxy.url) as transport:
                result = await transport.diagnose('http://target.example', DomainCriteria(contains=b'expected'))
        self.assertEqual(result['error_stage'], 'expected_response')
        self.assertFalse(result['status'])
        self.assertTrue(result['connection_reachable'])

    async def test_size_limit_explicit_status_and_no_fallback(self):
        async with FakeProxy(responses=[(201, b'a' * 500)]) as proxy:
            async with DomainTransport(proxy.url, TransportSettings(max_response_bytes=32)) as transport:
                result = await transport.diagnose('http://target.example', DomainCriteria(statuses=(201,), contains=b'a'))
        self.assertFalse(result['status'])
        self.assertEqual(result['error_stage'], 'response_size')
        async with FakeProxy(responses=[(403, b'')]) as proxy:
            async with DomainTransport(proxy.url) as transport:
                result = await transport.diagnose('http://target.example', DomainCriteria(statuses=(403,)))
        self.assertTrue(result['status'])  # Caller explicitly requested this status.
        async with FakeProxy() as target:
            async with FakeProxy() as dead:
                route = dead.url
            async with DomainTransport(route) as transport:
                result = await transport.diagnose(f'http://127.0.0.1:{target.port}')
            self.assertFalse(result['status'])
            self.assertIsNone(result['connection_reachable'])
            self.assertEqual(target.accepts, 0)

    async def test_http_and_remote_socks_preserve_target_and_proxy_routing(self):
        for protocol in ['http', 'socks5h']:
            async with FakeProxy(protocol, responses=[(200, b'ok')]) as proxy:
                with patch.dict('os.environ', HTTP_PROXY='http://127.0.0.1:1', NO_PROXY='*'):
                    async with DomainTransport(proxy.url) as transport:
                        result = await transport.diagnose('http://target.example/a?b=1')
                self.assertTrue(result['status'])
                self.assertIn(b'/a?b=1', proxy.requests[0])
                if protocol == 'socks5h':
                    self.assertEqual(proxy.targets[0], (3, 'target.example', 80))

    async def test_incremental_fsync_interruption_unknown_and_exclusive_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'domain.jsonl'
            async with FakeProxy(responses=[(200, b'ok'), (200, b'later', 30)]) as proxy:
                task = asyncio.create_task(run_domain_checks([proxy.url],
                    ['http://target.example/one', 'http://target.example/two'], 1, path))
                for _ in range(1000):
                    await asyncio.sleep(.005)
                    if path.exists() and 'domain_result' in path.read_text() and len(proxy.requests) == 2:
                        break
                else:
                    self.fail('No incremental result before second call finished')
                prefix = path.read_text()
                self.assertNotIn('domain_terminal', prefix)
                self.assertNotIn('synthetic-password', prefix)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            records = [json.loads(line) for line in path.read_text().splitlines()]
            terminal = records[-1]
            self.assertEqual(terminal['disposition'], 'interrupted')
            self.assertEqual((terminal['started'], terminal['successful'], terminal['unknown']), (2, 1, 1))
            self.assertIsNone(records[-2]['status'])
            with self.assertRaises(FileExistsError):
                await run_domain_checks([], ['example.com'], 1, path)
            self.assertEqual(records, [json.loads(line) for line in path.read_text().splitlines()])

    async def test_cartesian_product_memory_is_bounded(self):
        # Ten million pairs; a preallocated product exceeds the memory bound.
        selection = DomainSelection(tuple('http://target.example' for _ in range(1000)), 7, 'all')
        admitted = []
        entered = asyncio.Event()
        async def slow(transport, target, criteria):
            admitted.append(target)
            if len(admitted) == 3:
                entered.set()
            await asyncio.Event().wait()
        with tempfile.TemporaryDirectory() as tmp, patch.object(DomainTransport, 'diagnose', slow):
            tracemalloc.start()
            task = asyncio.create_task(run_domain_checks(
                ('http://proxy.example:8080' for _ in range(10000)), (), 3,
                Path(tmp) / 'domain.jsonl', selection=selection))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                _, peak = tracemalloc.get_traced_memory()
                self.assertLess(peak, 5_000_000)
                self.assertEqual(len(admitted), 3)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                tracemalloc.stop()

    async def test_completed_summary_reconciles_without_egress_observations(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'domain.jsonl'
            async with FakeProxy(responses=[(200, b'synthetic-body-secret'), (429, b'no')]) as proxy:
                summary = await run_domain_checks([proxy.url],
                    ['http://target.example/private?token=synthetic-target-secret', 'http://target.example/b'],
                    1, path, criteria=DomainCriteria(contains=b'synthetic-body-secret'))
            records = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual((summary['completed'], summary['successful'], summary['failed']), (2, 1, 1))
            self.assertEqual(records[-1]['disposition'], 'completed')
            self.assertFalse(any('egress_ip' in r for r in records))
            for secret in ('synthetic-body-secret', 'synthetic-target-secret', 'synthetic-password', 'private?'):
                self.assertNotIn(secret, path.read_text())
            self.assertTrue(records[0]['transport']['tls_verification'])
            self.assertFalse(records[0]['transport']['trust_env'])


class DomainTLS(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        wire.TLSTransportTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        wire.TLSTransportTests.tearDownClass()

    async def test_target_tls_verification_and_no_downgrade(self):
        for trusted in [True, False]:
            async with FakeProxy(tunnel_context=wire.TLSTransportTests.server_context,
                                 responses=[(200, b'content')]) as proxy:
                context = patch('aioproxycheck.transport.ssl.create_default_context',
                                return_value=wire.TLSTransportTests.client_context) if trusted else nullcontext()
                with context:
                    async with DomainTransport(proxy.url) as transport:
                        result = await transport.diagnose('https://echo.example.com/path')
            self.assertEqual(result['status'], trusted)
            self.assertEqual(result['tls_verified'], trusted)
            self.assertEqual(result['error_stage'], None if trusted else 'tls')
            self.assertEqual(len(proxy.requests), 2 if trusted else 1)
