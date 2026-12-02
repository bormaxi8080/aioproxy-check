"""Offline source/provenance acceptance; all identifiers and URLs are synthetic."""

import asyncio
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import aiohttp
from aiohttp import web

from aioproxycheck import RunConfig
from aioproxycheck.contracts import ContractError
from aioproxycheck.sources import (PoolConfig, PoolSnapshot, SourceAccess, SourceConfig,
                                   SourceError, load_pool, sampling_fingerprint)


ROOT = Path(__file__).resolve().parents[1]
SECRET = 'synthetic-source-password'
PROXY = f'http://demo:{SECRET}@proxy.example.com:8080'
OTHER = 'socks5h://other.example.com:1080'


def config(*sources):
    return PoolConfig(pool_id='synthetic-pool', provider_label='example-provider',
                      zone_label='example-zone', sources=tuple(sources))


def stdin_source(**changes):
    return SourceConfig(source_id='input', kind='stdin', location='-', **changes)


async def read_text(text, **source_changes):
    return await load_pool(config(stdin_source(**source_changes)), stdin=io.BytesIO(text.encode()))


class SourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_order_duplicates_and_every_line_membership_are_preserved(self):
        text = f'# comment\n{PROXY}\n\n{OTHER}\n{PROXY}\nbad input\n'
        loaded = await read_text(text)
        snap = loaded.snapshot
        self.assertEqual(loaded.routing_urls, (PROXY, OTHER, PROXY))
        self.assertEqual([line.status for line in snap.lines],
                         ['skipped', 'valid', 'skipped', 'valid', 'valid', 'invalid'])
        self.assertEqual((snap.duplicate_count, snap.invalid_count, snap.skipped_count), (1, 1, 2))
        self.assertEqual((snap.lines[4].duplicate_source_id, snap.lines[4].duplicate_line_number), ('input', 2))
        self.assertEqual(snap.proxies[1].dns_mode, 'remote')
        self.assertEqual(PoolSnapshot.from_json(snap.to_json()), snap)
        self.assertEqual(snap.sources[0].size_bytes, len(text.encode()))
        self.assertEqual(snap.sources[0].read_at.utcoffset().total_seconds(), 0)

    async def test_reordering_normalization_comments_and_raw_snapshot_identity(self):
        first = (await read_text(f'{PROXY}\n{OTHER}\n{PROXY}\n')).snapshot
        second = (await read_text(f'# changed\n{OTHER}\r\n{PROXY}\n{PROXY}\n')).snapshot
        self.assertEqual(first.membership_fingerprint, second.membership_fingerprint)
        self.assertEqual(first.credential_fingerprint, second.credential_fingerprint)
        self.assertNotEqual(first.sources[0].raw_fingerprint, second.sources[0].raw_fingerprint)
        normalized = (await read_text(PROXY.replace('http://', 'HTTP://'))).snapshot
        single = (await read_text(PROXY)).snapshot
        self.assertEqual(normalized.credential_fingerprint, single.credential_fingerprint)
        self.assertNotEqual(normalized.sources[0].raw_fingerprint, single.sources[0].raw_fingerprint)
        self.assertNotEqual(first.membership_fingerprint, single.membership_fingerprint)

    async def test_membership_account_credentials_labels_and_sampling_are_separate(self):
        first = (await read_text(PROXY, credential_ref='account-a')).snapshot
        account = (await read_text(PROXY, credential_ref='account-b')).snapshot
        password = (await read_text(PROXY.replace(SECRET, 'synthetic-other-password'), credential_ref='account-a')).snapshot
        gateway = (await read_text(PROXY.replace(':8080', ':8081'), credential_ref='account-a')).snapshot
        for changed in (account, password):
            self.assertEqual(first.membership_fingerprint, changed.membership_fingerprint)
            self.assertNotEqual(first.credential_fingerprint, changed.credential_fingerprint)
        self.assertNotEqual(first.membership_fingerprint, gateway.membership_fingerprint)
        labels = replace(config(stdin_source(credential_ref='account-a')), zone_label='other-zone')
        label_snap = (await load_pool(labels, stdin=io.StringIO(PROXY))).snapshot
        self.assertEqual(first.credential_fingerprint, label_snap.credential_fingerprint)
        self.assertNotEqual(first.configuration_fingerprint, label_snap.configuration_fingerprint)
        run = RunConfig(run_id='run-1', pool_id=first.pool_id,
                        proxy_ids=tuple(p.proxy_id for p in first.proxies),
                        endpoints=('https://echo.example.com',), concurrency=2)
        self.assertEqual(sampling_fingerprint(run), sampling_fingerprint(replace(
            run, run_id='run-2', pool_id='other-pool', proxy_ids=())))
        for changes in ({'concurrency': 3}, {'connection_policy': 'fresh'}, {'ip_family': 'ipv6'},
                        {'endpoints': ('https://other.example.com',)}, {'retries': 3}):
            self.assertNotEqual(sampling_fingerprint(run), sampling_fingerprint(replace(run, **changes)))

    async def test_arbitrary_files_multisource_and_refresh_never_write(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / f'{SECRET}.txt'
            path.write_text(PROXY + '\n', encoding='utf-8')
            path.chmod(0o400)
            cfg = config(SourceConfig(source_id='file-a', kind='file', location=str(path)), stdin_source())
            first = await load_pool(cfg, stdin=io.BytesIO((PROXY + '\n' + OTHER).encode()))
            self.assertEqual(first.snapshot.duplicate_count, 1)
            duplicate = first.snapshot.lines[1]
            self.assertEqual((duplicate.duplicate_source_id, duplicate.duplicate_line_number), ('file-a', 1))
            self.assertEqual(path.read_text(), PROXY + '\n')
            path.chmod(0o600)
            path.write_text(OTHER, encoding='utf-8')
            second = await load_pool(cfg, stdin=io.BytesIO(PROXY.encode()))
            self.assertNotEqual(first.snapshot.sources[0].raw_fingerprint, second.snapshot.sources[0].raw_fingerprint)
            self.assertEqual(first.routing_urls, (PROXY, PROXY, OTHER))
            self.assertEqual(path.read_text(), OTHER)
            public = first.snapshot.to_json() + repr(first) + repr(cfg)
            self.assertNotIn(SECRET, public)
            self.assertNotIn(str(path), public)

    async def test_strict_private_config_relative_paths_and_no_implicit_network(self):
        data = {'schema_version': 1, 'pool_id': 'pool', 'provider_label': 'provider', 'zone_label': 'zone',
                'sources': [{'source_id': 'file', 'kind': 'file', 'location': 'nested/list.txt',
                             'credential_ref': 'account-a', 'default_scheme': 'socks5h'}]}
        cfg = PoolConfig.from_dict(data, base_path=Path('/tmp/synthetic-config'))
        self.assertEqual(cfg.sources[0].location, '/tmp/synthetic-config/nested/list.txt')
        self.assertEqual(cfg.sources[0].default_scheme, 'socks5h')
        self.assertNotIn('account-a', repr(cfg))
        for invalid in ({**data, 'schema_version': True}, {**data, 'surprise': SECRET},
                        {**data, 'sources': [dict(data['sources'][0], raw_secret=SECRET)]},
                        {**data, 'pool_id': 'bad label'}):
            with self.assertRaises(SourceError) as error:
                PoolConfig.from_dict(invalid)
            self.assertNotIn(SECRET, str(error.exception))
        with self.assertRaises(SourceError):
            config(stdin_source(), stdin_source())
        with self.assertRaises(SourceError):
            SourceConfig(source_id='url', kind='url', location=f'https://demo:{SECRET}@example.com')
        url = SourceConfig(source_id='url', kind='url', location=f'https://example.com/{SECRET}?key={SECRET}')
        untouched = io.BytesIO(PROXY.encode())
        with patch('aioproxycheck.sources.aiohttp.ClientSession') as network:
            with self.assertRaises(SourceError):
                await load_pool(config(stdin_source(), url), stdin=untouched)
            network.assert_not_called()
        self.assertEqual(untouched.tell(), 0)

    async def test_byte_limit_invalid_encoding_and_safe_read_errors(self):
        for body, limit in [(b'12345', 4), (b'\xff', 50)]:
            with self.assertRaises(SourceError):
                await load_pool(config(stdin_source()), stdin=io.BytesIO(body), max_bytes=limit)
        with self.assertRaises(SourceError):
            await load_pool(config(stdin_source()), stdin=io.BytesIO(b''), max_bytes=0)
        broken = io.BytesIO()
        broken.close()
        with self.assertRaises(SourceError):
            await load_pool(config(stdin_source()), stdin=broken)
        with self.assertRaises(SourceError) as error:
            await load_pool(config(SourceConfig(source_id='file', kind='file', location='/missing/' + SECRET)))
        self.assertNotIn(SECRET, str(error.exception))
        loaded = await load_pool(config(stdin_source()), stdin=io.BytesIO(b'\xef\xbb\xbf' + PROXY.encode()))
        self.assertEqual(loaded.routing_urls, (PROXY,))
        bad = loaded.snapshot.to_dict()
        bad['sources'][0]['raw_fingerprint'] = 'invalid'
        with self.assertRaises(ContractError):
            PoolSnapshot.from_dict(bad)
        for mutate in (lambda data: data['lines'].clear(),
                       lambda data: data.update(membership_fingerprint='0' * 64),
                       lambda data: data['proxies'].clear(),
                       lambda data: data['lines'][0].update(duplicate_source_id='input', duplicate_line_number=1)):
            bad = loaded.snapshot.to_dict()
            mutate(bad)
            with self.assertRaises(ContractError):
                PoolSnapshot.from_dict(bad)


class UrlSourceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.body = PROXY.encode()
        self.status = 200
        self.delay = 0
        self.encoding = 'identity'
        async def source(request):
            self.requests.append(request)
            if self.delay:
                await asyncio.sleep(self.delay)
            return web.Response(body=self.body, status=self.status,
                                headers={'Location': '/other', 'Content-Encoding': self.encoding})
        app = web.Application()
        app.router.add_get('/{tail:.*}', source)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, '127.0.0.1', 0)
        await site.start()
        self.url = f'http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/{SECRET}?key={SECRET}'
        self.cfg = config(SourceConfig(source_id='download', kind='url', location=self.url))

    async def asyncTearDown(self):
        await self.runner.cleanup()

    def access(self, **changes):
        return SourceAccess(run_id='run-1', allowed_urls=frozenset({self.url}), max_requests=changes.pop('max_requests', 1), **changes)

    async def test_explicit_get_scope_budgets_refresh_and_environment_routing(self):
        access = self.access(max_requests=2)
        with patch.dict(os.environ, {'HTTP_PROXY': 'http://127.0.0.1:1', 'NO_PROXY': ''}):
            first = await load_pool(self.cfg, access=access)
            self.body = OTHER.encode()
            second = await load_pool(self.cfg, access=access)
        self.assertEqual(access.requests_used, 2)
        self.assertEqual([request.method for request in self.requests], ['GET', 'GET'])
        self.assertEqual(first.routing_urls, (PROXY,))
        self.assertNotEqual(first.snapshot.membership_fingerprint, second.snapshot.membership_fingerprint)
        with self.assertRaises(SourceError):
            await load_pool(self.cfg, access=access)
        with self.assertRaises(SourceError):
            await load_pool(self.cfg, access=SourceAccess(run_id='run', allowed_urls=frozenset({self.url + 'other'}), max_requests=1))
        self.assertEqual(len(self.requests), 2)
        public = first.snapshot.to_json() + repr(first) + repr(self.cfg) + repr(access)
        self.assertNotIn(SECRET, public)
        self.assertNotIn(self.url, public)

    async def test_redirect_http_failure_and_compression_never_retry(self):
        for status, encoding in [(302, 'identity'), (401, 'identity'), (503, 'identity'), (200, 'gzip')]:
            self.status, self.encoding = status, encoding
            before = len(self.requests)
            access = self.access()
            with self.assertRaises(SourceError) as error:
                await load_pool(self.cfg, access=access)
            self.assertNotIn(SECRET, str(error.exception))
            self.assertEqual(len(self.requests), before + 1)
            self.assertEqual(access.requests_used, 1)

    async def test_download_size_timeout_and_failure_are_safe_and_consumed(self):
        with self.assertRaises(SourceError):
            await load_pool(self.cfg, access=self.access(), max_bytes=2)
        self.delay = .1
        scope = self.access(timeout_seconds=.01)
        with self.assertRaises(SourceError):
            await load_pool(self.cfg, access=scope)
        self.assertEqual(scope.requests_used, 1)
        scope = self.access()
        with patch('aioproxycheck.sources.aiohttp.ClientSession.get', side_effect=aiohttp.ClientConnectionError(self.url)):
            with self.assertRaises(SourceError) as error:
                await load_pool(self.cfg, access=scope)
        self.assertEqual(scope.requests_used, 1)
        self.assertNotIn(SECRET, str(error.exception))

    async def test_engine_parameters_keep_tls_verification_and_disable_hidden_retries(self):
        original = aiohttp.ClientSession.get
        def capture(session, *args, **kwargs):
            self.assertFalse(session.trust_env)
            self.assertFalse(session._retry_connection)
            self.assertFalse(kwargs['allow_redirects'])
            self.assertEqual(kwargs['ssl'].verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(kwargs['ssl'].check_hostname)
            self.assertGreater(session.timeout.total, 0)
            return original(session, *args, **kwargs)
        with patch('aioproxycheck.sources.aiohttp.ClientSession.get', capture):
            await load_pool(self.cfg, access=self.access())


class SourceCliTests(unittest.TestCase):
    def invoke(self, directory, script, args, stdin=None):
        guard = Path(directory) / 'guard'
        guard.mkdir(exist_ok=True)
        (guard / 'sitecustomize.py').write_text(
            "import socket\ndef forbidden(*a, **k): raise AssertionError('offline network guard')\n"
            "socket.socket.connect = forbidden\nsocket.getaddrinfo = forbidden\n")
        command = [sys.executable, '-B', '-m', 'aioproxycheck'] if script is None else [sys.executable, '-B', str(ROOT / script)]
        return subprocess.run(command + args, cwd=directory, input=stdin, capture_output=True, text=True, timeout=15,
                              env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1',
                                       PYTHONPATH=os.pathsep.join([str(guard), str(ROOT)])))

    def test_all_list_clis_accept_arbitrary_path_stdin_and_old_bare_name(self):
        for script in (None, 'check_proxies.py', 'aioproxy_check.py'):
            with self.subTest(script=script), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'nested' / f'{SECRET}.txt'
                path.parent.mkdir()
                path.write_text(PROXY)
                (Path(directory) / 'proxy').mkdir()
                (Path(directory) / 'proxy' / 'legacy.txt').write_text(PROXY)
                for name, stdin in [(str(path), None), ('nested/' + path.name, None), ('-', PROXY), ('legacy.txt', None)]:
                    result = self.invoke(directory, script, [name, '--inspect-input'], stdin)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout)['pool_id'], 'pool-default')
                    self.assertNotIn(SECRET, result.stdout + result.stderr)
                self.assertFalse((Path(directory) / 'actions.log').exists())
                self.assertEqual(path.read_text(), PROXY)
                result = self.invoke(directory, script, ['./legacy.txt', '--inspect-input'])
                self.assertEqual(result.returncode, 2, result.stderr)
                (Path(directory) / 'legacy.txt').write_text(OTHER)
                result = self.invoke(directory, script, ['legacy.txt', '--inspect-input'])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)['proxies'][0]['scheme'], 'socks5h')

    def test_config_cli_inspection_and_fail_closed_url_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / 'list.txt').write_text(PROXY)
            data = {'schema_version': 1, 'pool_id': 'example-pool', 'provider_label': 'example-provider',
                    'sources': [{'source_id': 'local', 'kind': 'file', 'location': 'list.txt',
                                 'credential_ref': 'synthetic-account-reference'}]}
            cfg = path / 'private.json'
            cfg.write_text(json.dumps(data))
            result = self.invoke(directory, None, ['--source-config', str(cfg), '--inspect-input'])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['pool_id'], 'example-pool')
            self.assertNotIn('synthetic-account-reference', result.stdout)
            data['sources'] = [{'source_id': 'download', 'kind': 'url', 'location': f'https://example.com/{SECRET}'}]
            cfg.write_text(json.dumps(data))
            for args in [[], ['list.txt', '--source-config', str(cfg)],
                         ['--source-config', str(cfg)], ['list.txt', '--allow-source-url', 'unknown']]:
                result = self.invoke(directory, None, args + ['--inspect-input'])
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertNotIn(SECRET, result.stdout + result.stderr)
            self.assertFalse((path / 'actions.log').exists())

    def test_arbitrary_input_cannot_be_overwritten_by_cli_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ('actions.log', 'ok_proxies.txt', 'bad_proxies.txt'):
                path = Path(directory) / name
                path.write_text(PROXY)
                result = self.invoke(directory, None, [str(path), '--no-resolve-location'])
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(path.read_text(), PROXY)
                self.assertNotIn(SECRET, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
