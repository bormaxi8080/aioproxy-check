"""Offline wire-level HTTP/TLS/SOCKS transport and accounting acceptance."""

import asyncio
from dataclasses import replace
from datetime import timedelta
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import aiohttp
from python_socks import ProxyError

from aioproxycheck.contracts import Attempt, Probe
from aioproxycheck.transport import (
    Endpoint, Transport, TransportCancelledError, TransportConfigurationError, TransportSettings, _classify,
)


class FakeProxy:
    """Consumes real handshakes/requests but never opens an upstream socket."""

    def __init__(self, protocol="http", responses=(), *, auth_failure=False,
                 handshake_delay=0, tls_context=None, tunnel_context=None, host="127.0.0.1"):
        self.protocol = protocol
        self.responses = list(responses)
        self.auth_failure = auth_failure
        self.handshake_delay = handshake_delay
        self.tls_context = tls_context
        self.tunnel_context = tunnel_context
        self.host = host
        self.accepts = 0
        self.requests = []
        self.targets = []
        self.auth = []
        self.tasks = set()
        self.writers = set()

    async def __aenter__(self):
        self.server = await asyncio.start_server(self.handle, self.host, 0, ssl=self.tls_context)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()
        for writer in tuple(self.writers):
            writer.close()
        for task in tuple(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    @property
    def url(self):
        scheme = "https" if self.tls_context else self.protocol
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{scheme}://demo:synthetic-password@{host}:{self.port}"

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        self.writers.add(writer)
        self.accepts += 1
        try:
            await asyncio.sleep(self.handshake_delay)
            if self.protocol.startswith("socks5"):
                ver, count = await reader.readexactly(2)
                assert ver == 5
                await reader.readexactly(count)
                writer.write(b"\x05\x02")
                await writer.drain()
                ver, size = await reader.readexactly(2)
                user = await reader.readexactly(size)
                size = (await reader.readexactly(1))[0]
                password = await reader.readexactly(size)
                self.auth.append((user, password))
                writer.write(b"\x01\x01" if self.auth_failure else b"\x01\x00")
                await writer.drain()
                if self.auth_failure:
                    return
                ver, command, reserved, kind = await reader.readexactly(4)
                assert (ver, command, reserved) == (5, 1, 0)
                if kind == 3:
                    size = (await reader.readexactly(1))[0]
                    host = (await reader.readexactly(size)).decode()
                else:
                    host = str(ipaddress.ip_address(await reader.readexactly(4 if kind == 1 else 16)))
                port = int.from_bytes(await reader.readexactly(2), "big")
                self.targets.append((kind, host, port))
                writer.write(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x50")
                await writer.drain()
                if self.tunnel_context:
                    await writer.start_tls(self.tunnel_context)
            elif self.protocol == "socks4":
                head = await reader.readexactly(8)
                assert head[:2] == b"\x04\x01"
                user = await reader.readuntil(b"\x00")
                self.auth.append(user[:-1])
                self.targets.append((1, str(ipaddress.ip_address(head[4:])), int.from_bytes(head[2:4], "big")))
                writer.write(b"\x00\x5b\x00\x00\x00\x00\x00\x00" if self.auth_failure
                             else b"\x00\x5a" + head[2:])
                await writer.drain()
                if self.auth_failure:
                    return
            while True:
                request = await reader.readuntil(b"\r\n\r\n")
                self.requests.append(request)
                if request.startswith(b"CONNECT ") and self.tunnel_context:
                    writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                    await writer.drain()
                    await writer.start_tls(self.tunnel_context)
                    continue
                response = self.responses.pop(0) if self.responses else (200, b"192.0.2.1")
                if response is None:
                    return  # Drop before response: engine must not secretly reissue GET.
                if isinstance(response, bytes):
                    writer.write(response)
                    await writer.drain()
                    continue
                status, body, *options = response
                delay = options[0] if options else 0
                await asyncio.sleep(delay)
                writer.write(f"HTTP/1.1 {status} Test\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, ssl.SSLError):
                pass
            self.writers.discard(writer)
            self.tasks.discard(task)


def logical(transport, endpoint, number=1):
    return Probe(run_id="test-run", probe_id=f"probe-{number}", proxy_id=transport.proxy.proxy_id,
                 endpoint=endpoint.origin, endpoint_id=endpoint.endpoint_id)


async def collect(transport, endpoints, *, strategy="alternate", number=1):
    return [result async for result in transport.probe(logical(transport, endpoints[0], number),
                                                     endpoints, strategy=strategy)]


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_proxy_is_explicit_ignores_environment_and_records_safe_metadata(self):
        endpoint = Endpoint("http://echo.example.com/private?token=synthetic-target-secret")
        async with FakeProxy() as proxy:
            with patch.dict(os.environ, HTTP_PROXY="http://127.0.0.1:1", NO_PROXY="*", ALL_PROXY="http://127.0.0.1:1"):
                async with Transport(proxy.url) as transport:
                    results = await collect(transport, (endpoint,))
                    metadata = transport.metadata(endpoints=(endpoint,))
                    counts = transport.counts
        result = results[0]
        self.assertTrue(result.attempt.success)
        self.assertEqual(result.observation.egress_ip, "192.0.2.1")
        self.assertIn(b"GET http://echo.example.com/private?token=", proxy.requests[0])
        self.assertIn(b"Proxy-Authorization: Basic ", proxy.requests[0])
        self.assertEqual((counts["logical_probes"], counts["actual_attempts"], counts["retries"]), (1, 1, 0))
        self.assertEqual(result.attempt, Attempt.from_json(result.attempt.to_json()))
        self.assertEqual(result.attempt.started_at.utcoffset(), timedelta(0))
        self.assertGreaterEqual(result.attempt.duration_seconds, 0)
        for key in ("engine_version", "aiohttp_socks_version", "python_socks_version", "http_version"):
            self.assertTrue(metadata[key])
        for key in ("trust_env", "redirects", "implicit_retries", "curl_compatibility"):
            self.assertFalse(metadata[key])
        self.assertTrue(metadata["tls_verification"])
        text = json.dumps(metadata) + repr(transport) + repr(endpoint) + repr(result)
        for secret in ("synthetic-password", "synthetic-target-secret", "demo:", "private?", "token="):
            self.assertNotIn(secret, text)

    async def test_proxy_failure_never_contacts_the_direct_target(self):
        async with FakeProxy() as origin:
            endpoint = Endpoint(f"http://127.0.0.1:{origin.port}")
            async with FakeProxy() as proxy:
                proxy_url = proxy.url
            async with Transport(proxy_url, TransportSettings(retries=1, retry_backoff=0)) as transport:
                results = await collect(transport, (endpoint,))
            self.assertEqual(len(results), 2)
            self.assertTrue(all(r.attempt.error_stage == "connect" for r in results))
            self.assertEqual(origin.accepts, 0)

    async def test_socks5h_remote_dns_and_socks5_local_dns_reach_wire(self):
        loop = asyncio.get_running_loop()
        original = loop.getaddrinfo
        looked_up = []

        async def local_lookup(host, port, **kwargs):
            looked_up.append((host, kwargs.get("family")))
            if host == "echo.example.com":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.10", port))]
            return await original(host, port, **kwargs)

        with patch.object(loop, "getaddrinfo", side_effect=local_lookup):
            for scheme, expected in (("socks5h", (3, "echo.example.com", 80)),
                                     ("socks5", (1, "192.0.2.10", 80))):
                looked_up.clear()
                async with FakeProxy("socks5") as proxy:
                    async with Transport(proxy.url.replace("socks5://", scheme + "://"),
                                         TransportSettings(ip_family="ipv4")) as transport:
                        results = await collect(transport, (Endpoint("http://echo.example.com"),))
                self.assertTrue(results[0].attempt.success)
                self.assertEqual(proxy.targets, [expected])
                self.assertEqual(proxy.auth, [(b"demo", b"synthetic-password")])
                self.assertEqual(any(h == "echo.example.com" for h, _ in looked_up), scheme == "socks5")
                self.assertTrue(all(f == socket.AF_INET for _, f in looked_up))
                self.assertEqual(results[0].attempt.dns_mode, "remote" if scheme == "socks5h" else "local")

    async def test_socks4_local_dns_and_protocol(self):
        async with FakeProxy("socks4") as proxy:
            async with Transport(proxy.url) as transport:
                results = await collect(transport, (Endpoint("http://192.0.2.8:8080"),))
        self.assertTrue(results[0].attempt.success)
        self.assertEqual(proxy.targets, [(1, "192.0.2.8", 8080)])
        self.assertEqual(results[0].attempt.protocol, "socks4")

    async def test_literal_ipv6_target_and_local_ipv6_dns_with_socks5(self):
        loop = asyncio.get_running_loop()
        original = loop.getaddrinfo

        async def lookup(host, port, **kwargs):
            if host == "echo.example.com":
                self.assertEqual(kwargs["family"], socket.AF_INET6)
                return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::2", port, 0, 0))]
            return await original(host, port, **kwargs)

        with patch.object(loop, "getaddrinfo", side_effect=lookup):
            async with FakeProxy("socks5", host="::1") as proxy:
                async with Transport(proxy.url, TransportSettings(ip_family="ipv6")) as transport:
                    result = await collect(transport, (Endpoint("http://echo.example.com"),))
                self.assertTrue(result[0].attempt.success)
                self.assertEqual(proxy.targets, [(4, "2001:db8::2", 80)])
            async with FakeProxy("socks5") as proxy:
                async with Transport(proxy.url.replace("socks5:", "socks5h:")) as transport:
                    result = await collect(transport, (Endpoint("http://[2001:db8::3]"),))
                self.assertTrue(result[0].attempt.success)
                self.assertEqual(proxy.targets, [(4, "2001:db8::3", 80)])

    async def test_retries_have_unique_records_counts_and_no_internal_get_retry(self):
        responses = [None, (503, b"failure"), (200, b'{"ip":"2001:0db8:0:0::1"}')]
        async with FakeProxy(responses=responses) as proxy:
            async with Transport(proxy.url, TransportSettings(retries=2, retry_backoff=0)) as transport:
                results = await collect(transport, (Endpoint("http://echo.example.com"),))
                counts = transport.counts
        self.assertEqual(len(proxy.requests), 3)
        self.assertEqual([r.attempt.attempt_number for r in results], [1, 2, 3])
        self.assertEqual([r.retry_number for r in results], [0, 1, 2])
        self.assertEqual([r.attempt.error_stage for r in results], ["read", "http", None])
        self.assertEqual(len({r.attempt.attempt_id for r in results}), 3)
        self.assertEqual(results[-1].observation.egress_ip, "2001:db8::1")
        self.assertEqual(counts, dict(logical_probes=1, actual_attempts=3, retries=2,
                                     successful_attempts=1, failed_attempts=2, unknown_attempts=0))

    async def test_fresh_and_reuse_control_real_connection_counts(self):
        for protocol in ("http", "socks5"):
            for policy, expected in (("fresh", 2), ("reuse", 1)):
                with self.subTest(protocol=protocol, policy=policy):
                    async with FakeProxy(protocol) as proxy:
                        async with Transport(proxy.url, TransportSettings(connection_policy=policy)) as transport:
                            endpoint = Endpoint("http://192.0.2.5")
                            await collect(transport, (endpoint,), number=1)
                            await collect(transport, (endpoint,), number=2)
                    self.assertEqual(proxy.accepts, expected)
                    self.assertEqual(len(proxy.requests), 2)
                    self.assertEqual(transport.metadata()["connection_policy"], policy)
                    with self.assertRaises((AttributeError, TypeError)):
                        transport.settings = TransportSettings()

    async def test_auth_failure_is_terminal_across_retries_and_endpoints(self):
        endpoints = (Endpoint("http://192.0.2.1"), Endpoint("http://192.0.2.2"))
        for protocol in ("http", "socks5"):
            async with FakeProxy(protocol, responses=[(407, b"synthetic-password")], auth_failure=True) as proxy:
                async with Transport(proxy.url, TransportSettings(retries=4)) as transport:
                    results = await collect(transport, endpoints, strategy="verify")
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].attempt.error_stage, "proxy_auth")
            self.assertFalse(results[0].retryable)
            self.assertNotIn("synthetic-password", repr(results))

    async def test_alternate_and_verify_keep_different_request_rotating_ips(self):
        endpoints = (Endpoint("http://192.0.2.1"), Endpoint("http://192.0.2.2"))
        for strategy, responses, ips in (
                ("alternate", [(200, b"192.0.2.10"), (200, b"192.0.2.11")], ["192.0.2.10"]),
                ("alternate", [(503, b"error"), (200, b"192.0.2.11")], ["192.0.2.11"]),
                ("verify", [(200, b"192.0.2.10"), (200, b"192.0.2.11")], ["192.0.2.10", "192.0.2.11"])):
            async with FakeProxy(responses=responses) as proxy:
                async with Transport(proxy.url, TransportSettings(retries=0)) as transport:
                    results = await collect(transport, endpoints, strategy=strategy)
                    self.assertEqual(transport.counts["logical_probes"], 1)
                    self.assertEqual(transport.counts["retries"], 0)
                    self.assertEqual(transport.counts["actual_attempts"], len(results))
            self.assertEqual([r.observation.egress_ip for r in results if r.observation], ips)
            self.assertEqual(len(proxy.requests), len(results))
            self.assertEqual([r.attempt.endpoint_id for r in results], [e.endpoint_id for e in endpoints[:len(results)]])

    async def test_response_limits_invalid_ip_and_redirects_never_followed(self):
        for body in (b"x" * 100, b'{"ip":"192.0.2.999"}', b'{"ip":"192.0.2.1, 192.0.2.2"}',
                     b'{"ip":"fe80::1%lo0"}', b"\xff", b"null", b"192.0.2.1/32"):
            async with FakeProxy(responses=[(200, body)]) as proxy:
                async with Transport(proxy.url, TransportSettings(max_response_bytes=32, retries=3)) as transport:
                    results = await collect(transport, (Endpoint("http://192.0.2.1"),))
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].attempt.error_stage, "response")
            self.assertFalse(results[0].retryable)
        async with FakeProxy(responses=[(302, b"redirect")]) as proxy:
            async with Transport(proxy.url) as transport:
                results = await collect(transport, (Endpoint("http://192.0.2.1"),))
        self.assertEqual(len(proxy.requests), 1)
        self.assertEqual(results[0].attempt.error_stage, "http")

    async def test_exact_response_size_boundary_and_common_json_formats(self):
        for body in (b"192.0.2.1", b'{"origin":"192.0.2.1"}', b'{"query":"192.0.2.1"}', b'"192.0.2.1"'):
            async with FakeProxy(responses=[(200, body)]) as proxy:
                async with Transport(proxy.url, TransportSettings(max_response_bytes=len(body))) as transport:
                    results = await collect(transport, (Endpoint("http://192.0.2.1"),))
            self.assertTrue(results[0].attempt.success)

    async def test_chunked_body_limit_and_no_inflation_of_compressed_response(self):
        import gzip

        chunked = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n20\r\n" + b"x" * 32 + b"\r\n0\r\n\r\n"
        compressed = gzip.compress(b"192.0.2.1" + b" " * 100000)
        encoded = (f"HTTP/1.1 200 OK\r\nContent-Length: {len(compressed)}\r\nContent-Encoding: gzip\r\n\r\n".encode()
                   + compressed)
        for raw in (chunked, encoded):
            async with FakeProxy(responses=[raw]) as proxy:
                async with Transport(proxy.url, TransportSettings(max_response_bytes=16)) as transport:
                    results = await collect(transport, (Endpoint("http://192.0.2.1"),))
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].attempt.error_stage, "response")

    async def test_read_connect_and_total_timeout_outcomes(self):
        cases = [
            ("http", [(200, b"192.0.2.1", 0.2)], 0, TransportSettings(read_timeout=0.02, retries=0), "read"),
            ("socks5", [], 0.2, TransportSettings(connect_timeout=0.02, retries=0), "connect"),
            ("http", [(200, b"192.0.2.1", 0.2)], 0, TransportSettings(total_timeout=0.02, retries=0), "timeout"),
        ]
        for protocol, responses, delay, settings, stage in cases:
            async with FakeProxy(protocol, responses, handshake_delay=delay) as proxy:
                async with Transport(proxy.url, settings) as transport:
                    results = await collect(transport, (Endpoint("http://192.0.2.1"),))
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].attempt.error_stage, stage)
            self.assertTrue(results[0].retryable)

    async def test_dns_failure_has_no_direct_fallback_or_secret_text(self):
        loop = asyncio.get_running_loop()
        async with FakeProxy("socks5") as proxy:
            original = loop.getaddrinfo

            async def lookup(host, port, **kwargs):
                if host == "echo.example.com":
                    raise socket.gaierror("synthetic-target-secret")
                return await original(host, port, **kwargs)

            with patch.object(loop, "getaddrinfo", side_effect=lookup):
                async with Transport(proxy.url, TransportSettings(retries=0)) as transport:
                    result = (await collect(transport, (Endpoint("http://echo.example.com"),)))[0]
        self.assertEqual(result.attempt.error_stage, "dns")
        self.assertTrue(result.retryable)
        self.assertNotIn("synthetic-target-secret", repr(result))

    async def test_iterator_backpressure_and_cancellation_do_not_start_more_requests(self):
        async with FakeProxy(responses=[(503, b"error")]) as proxy:
            async with Transport(proxy.url, TransportSettings(retries=3, retry_backoff=0)) as transport:
                endpoint = Endpoint("http://192.0.2.1")
                iterator = transport.probe(logical(transport, endpoint), (endpoint,))
                await anext(iterator)
                await asyncio.sleep(0)
                self.assertEqual(len(proxy.requests), 1)
                self.assertEqual(transport.counts["actual_attempts"], 1)
                await iterator.aclose()
        async with FakeProxy(responses=[(200, b"192.0.2.1", 10)]) as proxy:
            async with Transport(proxy.url) as transport:
                task = asyncio.create_task(collect(transport, (Endpoint("http://192.0.2.1"),)))
                # Wait on the stand-in's observed request, never on public networking.
                async with asyncio.timeout(2):
                    while not proxy.requests:
                        await asyncio.sleep(0)
                task.cancel()
                with self.assertRaises(TransportCancelledError) as error:
                    await task
                self.assertIsNone(error.exception.result.attempt.success)
                self.assertEqual(error.exception.result.attempt.error_stage, "cancelled")
                self.assertEqual(transport.counts["actual_attempts"], 1)
                self.assertEqual(transport.counts["unknown_attempts"], 1)
                self.assertEqual(transport.counts["retries"], 0)

    async def test_preflight_configuration_and_identity_mismatch_make_no_attempt(self):
        endpoint = Endpoint("http://192.0.2.1")
        async with FakeProxy() as proxy:
            async with Transport(proxy.url) as transport:
                probe = logical(transport, endpoint)
                cases = [(replace(probe, proxy_id="proxy-0000000000000000"), (endpoint,), "alternate"),
                         (probe, (), "alternate"), (probe, (endpoint,), "implicit"),
                         (replace(probe, endpoint="http://192.0.2.2"), (endpoint,), "alternate")]
                for item, endpoints, strategy in cases:
                    with self.assertRaises(TransportConfigurationError):
                        _ = [r async for r in transport.probe(item, endpoints, strategy=strategy)]
                self.assertEqual(transport.counts["actual_attempts"], 0)
            self.assertEqual(proxy.accepts, 0)

    async def test_explicit_gateway_family_rejects_incompatible_literals_and_local_target_family(self):
        for route, family in (("http://127.0.0.1:8080", "ipv6"),
                              ("socks5://[::1]:1080", "ipv4")):
            with self.assertRaises(TransportConfigurationError):
                Transport(route, TransportSettings(ip_family=family))
        for scheme in ("http", "socks5h"):
            async with FakeProxy(scheme) as proxy:
                async with Transport(proxy.url, TransportSettings(ip_family="ipv4")) as transport:
                    results = await collect(transport, (Endpoint("http://[2001:db8::1]"),))
            # Remote target family is chosen by the proxy, independent of gateway.
            self.assertTrue(results[0].attempt.success)
            self.assertEqual(transport.metadata()["target_family_policy"], "proxy")
        async with FakeProxy("socks5") as proxy:
            async with Transport(proxy.url, TransportSettings(ip_family="ipv4")) as transport:
                with self.assertRaises(TransportConfigurationError):
                    await collect(transport, (Endpoint("http://[2001:db8::1]"),))
                self.assertEqual(transport.counts["actual_attempts"], 0)
            self.assertEqual(proxy.accepts, 0)


class ConfigurationTests(unittest.TestCase):
    def test_invalid_settings_and_urls_fail_safely_before_networking(self):
        for changes in ({"retries": -1}, {"retries": True}, {"read_timeout": 0},
                        {"connect_timeout": float("nan")}, {"total_timeout": float("inf")},
                        {"retry_backoff": -1}, {"max_response_bytes": 0},
                        {"connection_policy": "implicit"}, {"ip_family": "ipv5"}):
            with self.assertRaises(TransportConfigurationError):
                TransportSettings(**changes)
        for url in (None, "ftp://demo:synthetic-password@proxy.example.com:21", "http://bad:99999"):
            with self.assertRaises(TransportConfigurationError) as error:
                Transport(url)
            self.assertNotIn("synthetic", str(error.exception))
        for url in (None, "http://demo:synthetic-password@echo.example.com", "file:///tmp/x",
                    "http://echo.example.com:99999", "http://bad host", "http://echo.example.com\n"):
            with self.assertRaises(TransportConfigurationError) as error:
                Endpoint(url)
            self.assertNotIn("synthetic", str(error.exception))
        with self.assertRaises(TransportConfigurationError):
            Transport("socks4://proxy.example.com:1080", TransportSettings(ip_family="ipv6"))

    def test_retry_classification_is_conservative_and_secret_safe(self):
        for error, expected in ((ProxyError("private", error_code=2), ("proxy_auth", False)),
                                (ProxyError("private", error_code=5), ("connect", True)),
                                (ProxyError("private"), ("proxy_auth", False)),
                                (ssl.SSLError("private"), ("tls", False)),
                                (ValueError("private"), ("configuration", False)),
                                (RuntimeError("private"), ("unknown", False))):
            self.assertEqual(_classify(error), expected)


class TLSTransportTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("openssl"):
            raise unittest.SkipTest("TLS stand-in needs openssl to generate an ephemeral certificate")
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name)
        key, cert = root / "key.pem", root / "cert.pem"
        config = root / "openssl.cnf"
        config.write_text("[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n"
                          "[dn]\nCN=echo.example.com\n[ext]\nsubjectAltName=DNS:echo.example.com,IP:127.0.0.1\n")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-keyout", str(key), "-out", str(cert), "-config", str(config)],
                       check=True, capture_output=True, timeout=20)
        cls.server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.server_context.load_cert_chain(cert, key)
        cls.client_context = ssl.create_default_context(cafile=str(cert))

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    async def test_https_proxy_and_http_connect_keep_tls_verification(self):
        for tls_proxy, endpoint in ((True, "http://echo.example.com"),
                                    (False, "https://echo.example.com"),
                                    (True, "https://echo.example.com")):
            with self.subTest(tls_proxy=tls_proxy, endpoint=endpoint):
                async with FakeProxy(tls_context=self.server_context if tls_proxy else None,
                                     tunnel_context=self.server_context) as proxy:
                    with patch("aioproxycheck.transport.ssl.create_default_context", return_value=self.client_context):
                        async with Transport(proxy.url) as transport:
                            results = await collect(transport, (Endpoint(endpoint),))
                self.assertTrue(results[0].attempt.success)
                self.assertEqual(results[0].attempt.protocol, "https" if tls_proxy else "http")
                if endpoint.startswith("https"):
                    self.assertTrue(proxy.requests[0].startswith(b"CONNECT echo.example.com:443"))

    async def test_socks_local_dns_preserves_hostname_for_tls_sni_and_validation(self):
        loop = asyncio.get_running_loop()
        original = loop.getaddrinfo

        async def lookup(host, port, **kwargs):
            if host == "echo.example.com":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", port))]
            return await original(host, port, **kwargs)

        async with FakeProxy("socks5", tunnel_context=self.server_context) as proxy:
            with patch.object(loop, "getaddrinfo", side_effect=lookup):
                with patch("aioproxycheck.transport.ssl.create_default_context", return_value=self.client_context):
                    async with Transport(proxy.url) as transport:
                        results = await collect(transport, (Endpoint("https://echo.example.com"),))
        self.assertTrue(results[0].attempt.success)
        self.assertEqual(proxy.targets, [(1, "192.0.2.1", 443)])
        self.assertTrue(self.client_context.check_hostname)
        self.assertEqual(self.client_context.verify_mode, ssl.CERT_REQUIRED)

    async def test_untrusted_proxy_certificate_fails_without_retry(self):
        async with FakeProxy(tls_context=self.server_context) as proxy:
            async with Transport(proxy.url, TransportSettings(retries=3)) as transport:
                results = await collect(transport, (Endpoint("http://echo.example.com"),))
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].attempt.error_stage, "tls")
        self.assertFalse(results[0].retryable)
