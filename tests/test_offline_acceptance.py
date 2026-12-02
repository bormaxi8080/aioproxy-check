"""Installed CLI acceptance across real loopback wire traffic and durable files."""

import asyncio
import base64
import ipaddress
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import unittest

from test_transport import FakeProxy


class OfflineAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_services_rotation_interrupt_resume_and_three_run_comparison(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            async with FakeProxy(responses=[(200, b'192.0.2.10'), (200, b'192.0.2.11', 30)]) as proxy:
                (root / 'pool.txt').write_text(proxy.url + '\n')
                options = ['discover', 'pool.txt', '--endpoint', 'http://first.example.com/private-echo?key=hidden-echo',
                           '--endpoint', 'http://second.example.com/private-echo?key=hidden-echo',
                           '--endpoint-strategy', 'verify', '--rounds', '3', '--max-requests', '6',
                           '--concurrency', '1', '--retries', '0', '--rps', '1000', '--interval', '.001',
                           '--history-root', 'runs', '--rotation-behavior', 'connection']

                async def start(args):
                    return await asyncio.create_subprocess_exec(
                        sys.executable, '-B', '-m', 'aioproxycheck', *args, cwd=root,
                        env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'),
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

                async def cli(args, code=0):
                    process = await start(args)
                    try:
                        stdout, stderr = await asyncio.wait_for(process.communicate(), 20)
                        self.assertEqual(process.returncode, code, stderr.decode())
                        return (stdout if code == 0 else stderr).decode()
                    finally:
                        if process.returncode is None:
                            process.kill()
                            await process.wait()

                plan = json.loads(await cli([*options, '--plan']))
                self.assertFalse((root / 'runs').exists())
                self.assertEqual(proxy.requests, [])
                process = await start(options)
                try:
                    async with asyncio.timeout(20):
                        while len(proxy.requests) < 2:
                            await asyncio.sleep(.01)
                    process.send_signal(signal.SIGINT)
                    _, stderr = await asyncio.wait_for(process.communicate(), 20)
                    self.assertEqual(process.returncode, 130, stderr.decode())
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()
                parent = next((root / 'runs').iterdir())
                original = {p.name: p.read_bytes() for p in parent.iterdir()}
                first = json.loads(await cli(['report', str(parent)]))
                self.assertEqual(first['summary']['actual_attempts'], 2)
                self.assertEqual(first['summary']['unknown_attempts'], 1)
                self.assertEqual(first['summary']['disposition'], 'interrupted')
                resumed_plan = json.loads(await cli([*options, '--resume', str(parent), '--plan']))
                self.assertEqual(resumed_plan['remaining_requests'], 4)
                self.assertEqual(original, {p.name: p.read_bytes() for p in parent.iterdir()})
                self.assertEqual(len(proxy.requests), 2)

                proxy.responses[:] = [(200, body) for body in [b'192.0.2.11', b'192.0.2.12'] * 2]
                second_out = json.loads(await cli([*options, '--resume', str(parent)]))
                child = root / 'runs' / second_out['run_id']
                self.assertEqual(second_out['discovery']['actual_attempts'], 6)
                self.assertEqual(second_out['discovery']['prior_attempts'], 2)
                self.assertEqual(second_out['summary']['actual_attempts'], 4)
                self.assertEqual(second_out['summary']['disposition'], 'completed')
                for name, data in original.items():
                    self.assertEqual((parent / name).read_bytes(), data)

                proxy.responses[:] = [(200, body) for body in [b'192.0.2.10', b'192.0.2.13'] * 3]
                third_out = json.loads(await cli(options))
                third = root / 'runs' / third_out['run_id']
                self.assertEqual(len(proxy.requests), 12)
                requests = b''.join(proxy.requests)
                self.assertIn(b'http://first.example.com/private-echo', requests)
                self.assertIn(b'http://second.example.com/private-echo', requests)
                comparison_text = await cli(['compare', str(parent), str(child), str(third)])
                comparison = json.loads(comparison_text)
                self.assertEqual(comparison['union']['unique_address_count'], 4)
                self.assertEqual(comparison['intersection']['unique_address_count'], 0)
                self.assertEqual(comparison['cumulative'][2]['newly_observed']['ipv4']['addresses'], ['192.0.2.13'])
                strict = json.loads(await cli(['compare', str(parent), str(child), str(third), '--strict'], 2))
                self.assertEqual(strict['error'], 'incompatible_experiments')
                self.assertIn(parent.name, comparison['compatibility']['incomplete_run_ids'])
                report_text = await cli(['report', str(child)])
                report = json.loads(report_text)
                expanded = {str(ip) for cidr in report['observed']['ipv4']['exact_cidrs']
                            for ip in ipaddress.ip_network(cidr)}
                self.assertEqual(expanded, {'192.0.2.11', '192.0.2.12'})
                public = (json.dumps(plan) + json.dumps(resumed_plan) + comparison_text + report_text +
                          ''.join(p.read_text() for p in (root / 'runs').rglob('*') if p.is_file()))
                for canary in ('synthetic-password', 'hidden-echo', 'private-echo',
                               base64.b64encode(b'demo:synthetic-password').decode()):
                    self.assertNotIn(canary, public)


class ReleaseSafetyTests(unittest.TestCase):
    def test_artifact_checker_rejects_secrets_and_private_paths(self):
        import importlib.util
        import tarfile
        import zipfile

        spec = importlib.util.spec_from_file_location('artifact_check', Path(__file__).resolve().parents[1] / 'scripts/check_artifacts.py')
        checker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(checker)
        for text in ('http://account:secret@proxy.invalid:80', '-----BEGIN PRIVATE KEY-----', 'test-canary'):
            with self.assertRaises(ValueError):
                checker.check_content(text.encode(), canaries=('test-canary',))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'bad.whl'
            for name in ('.local/private.jsonl', 'aioproxycheck/../../secret.py', 'aioproxycheck/credentials.txt'):
                with zipfile.ZipFile(path, 'w') as archive:
                    archive.writestr(name, 'private')
                with self.assertRaises(ValueError):
                    checker.check_distribution(path)
            path = Path(directory) / 'bad.tar.gz'
            with tarfile.open(path, 'w:gz') as archive:
                link = tarfile.TarInfo('package/src/aioproxycheck/link.py')
                link.type = tarfile.SYMTYPE
                link.linkname = '/private/secret'
                archive.addfile(link)
            with self.assertRaises(ValueError):
                checker.check_distribution(path)

    def test_offline_guard_blocks_external_connect_and_dns(self):
        import subprocess

        guard = Path(__file__).resolve().parents[1] / 'scripts/offline_guard'
        code = '''import socket
for call in (lambda: socket.getaddrinfo('external.invalid', 80),
             lambda: socket.create_connection(('192.0.2.1', 80)),
             lambda: socket.socket().connect_ex(('192.0.2.1', 80)),
             lambda: socket.socket(type=socket.SOCK_DGRAM).sendto(b'x', ('192.0.2.1', 80))):
    try: call()
    except AssertionError: pass
    else: raise AssertionError('network guard did not block')
'''
        result = subprocess.run([sys.executable, '-B', '-c', code], env=dict(os.environ, PYTHONPATH=str(guard)),
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
