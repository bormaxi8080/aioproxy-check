"""Bounded proxy-only egress checks with one public record per engine call.

The async iterator yields before starting a retry or another endpoint so callers
can apply journal backpressure and request budgets. No shared/global session,
environment routing, redirects or implicit engine retries are used.
"""

import asyncio
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from importlib.metadata import version
import ipaddress
import json
import math
import socket
import ssl
import time
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import aiohttp
from aiohttp_socks import ProxyConnector
from aiohttp_socks.connector import _ResponseHandler
from python_socks import ProxyConnectionError, ProxyError, ProxyTimeoutError, ProxyType
from python_socks.async_.asyncio.v2 import Proxy

from .contracts import Attempt, Observation, Probe, ProxySpec
from .proxy_parser import parse_proxy


class TransportConfigurationError(ValueError):
    """A safe message only; rejected values never enter diagnostics."""


def _require(condition):
    if not condition:
        raise TransportConfigurationError("Invalid transport configuration.")


def _check_literal_family(host, family):
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return
    _require(family == "auto" or family == f"ipv{address.version}")


@dataclass(frozen=True, kw_only=True)
class TransportSettings:
    connect_timeout: float = 5
    read_timeout: float = 5
    total_timeout: float = 10
    max_response_bytes: int = 65536
    connection_policy: str = "fresh"
    ip_family: str = "auto"
    retries: int = 1
    retry_backoff: float = 0.2

    def __post_init__(self):
        for value in (self.connect_timeout, self.read_timeout, self.total_timeout):
            _require(type(value) in (int, float) and math.isfinite(value) and value > 0)
        _require(type(self.retry_backoff) in (int, float)
                 and math.isfinite(self.retry_backoff) and self.retry_backoff >= 0)
        _require(type(self.max_response_bytes) is int and self.max_response_bytes > 0)
        _require(type(self.retries) is int and self.retries >= 0)
        _require(self.connection_policy in ("fresh", "reuse"))
        _require(self.ip_family in ("auto", "ipv4", "ipv6"))

    @property
    def family(self):
        return {"auto": socket.AF_UNSPEC, "ipv4": socket.AF_INET,
                "ipv6": socket.AF_INET6}[self.ip_family]


@dataclass(frozen=True)
class Endpoint:
    """Private request URL plus an opaque, safe public target identity."""

    url: str = field(repr=False)
    endpoint_id: str = field(init=False)
    origin: str = field(init=False)

    def __post_init__(self):
        import hashlib

        try:
            parts = urlsplit(self.url)
            _require(parts.scheme in ("http", "https") and parts.hostname is not None
                     and parts.username is None and parts.password is None and not parts.fragment
                     and not any(c.isspace() or ord(c) < 32 for c in self.url))
            # Reuse the strict gateway parser for hosts and ports, without DNS.
            spec = ProxySpec.from_url(f"{parts.scheme}://{parts.netloc}"
                                     + (f":{443 if parts.scheme == 'https' else 80}"
                                        if parts.port is None else ""))
            host = f"[{spec.gateway_host}]" if ":" in spec.gateway_host else spec.gateway_host
            default_port = 443 if parts.scheme == "https" else 80
            origin = f"{parts.scheme}://{host}"
            if spec.gateway_port != default_port:
                origin += f":{spec.gateway_port}"
            object.__setattr__(self, "origin", origin)
            object.__setattr__(self, "endpoint_id", "endpoint-" + hashlib.sha256(self.url.encode()).hexdigest()[:16])
        except (ValueError, TypeError, AttributeError):
            raise TransportConfigurationError("Invalid endpoint configuration.") from None


@dataclass(frozen=True)
class AttemptResult:
    attempt: Attempt
    observation: Observation | None
    retryable: bool
    retry_number: int


class TransportCancelledError(asyncio.CancelledError):
    """Cancellation propagates with safe evidence for the in-flight request."""

    def __init__(self, result):
        super().__init__("Transport attempt cancelled; outcome unknown.")
        self.result = result


class _ResponseError(Exception):
    pass


class _DNSFailure(Exception):
    pass


class _FamilyResolver:
    def __init__(self, family):
        self.family = family

    async def resolve(self, host, port=0, family=socket.AF_UNSPEC):
        selected = self.family if self.family != socket.AF_UNSPEC else family
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(
                host, port, family=selected, type=socket.SOCK_STREAM)
            if not infos:
                raise socket.gaierror()
        except socket.gaierror:
            # aiohttp otherwise wraps this as a generic ClientOSError.
            raise _DNSFailure() from None
        return infos[0][0], infos[0][4][0]


class _SocksConnector(ProxyConnector):
    """Pinned aiohttp-socks adapter: enforce gateway and local-target family.

    Upstream's NoResolver is intentional for remote DNS, but its Python SOCKS
    socket and resolver do not inherit TCPConnector.family. Preserve the original
    target hostname for TLS SNI/verification while selecting local DNS addresses.
    _ResponseHandler and Proxy._resolver are covered by protocol integration
    tests and must be rechecked when upgrading the locked dependencies.
    """

    def __init__(self, *, family, **kwargs):
        self._routing_family = family
        # NoResolver carries hostnames, not socket addresses. Let either family
        # reach our adapter, which applies the policy to the real DNS/socket.
        super().__init__(family=socket.AF_UNSPEC, **kwargs)

    async def _connect_via_proxy(self, host, port, ssl=None, timeout=None):
        async with asyncio.timeout(timeout):
            resolver = _FamilyResolver(self._routing_family)
            _, gateway = await resolver.resolve(self._proxy_host, self._proxy_port)
            proxy = Proxy(proxy_type=self._proxy_type, host=gateway, port=self._proxy_port,
                          username=self._proxy_username, password=self._proxy_password,
                          rdns=self._rdns)
            proxy._resolver = resolver
            stream = await proxy.connect(dest_host=host, dest_port=port, dest_ssl=ssl,
                                         timeout=timeout)
            transport = stream.writer.transport
            protocol = _ResponseHandler(loop=self._loop, writer=stream.writer)
            transport.set_protocol(protocol)
            protocol.connection_made(transport)
            return transport, protocol


def _extract_ip(body):
    try:
        text = body.decode("utf-8").strip()
        try:
            payload = json.loads(text)
        except ValueError:
            payload = text
        if isinstance(payload, dict):
            payload = next((payload[key] for key in ("ip", "origin", "query") if key in payload), None)
        if not isinstance(payload, str) or "%" in payload:
            raise ValueError()
        return ipaddress.ip_address(payload.strip()).compressed
    except (ValueError, UnicodeError):
        raise _ResponseError() from None


def _classify(error):
    """Return safe stage and retry policy without copying exception text."""
    if isinstance(error, (aiohttp.ClientConnectorCertificateError, aiohttp.ClientSSLError, ssl.SSLError)):
        return "tls", False
    if isinstance(error, (aiohttp.InvalidURL, ValueError, UnicodeError)):
        return "configuration", False
    if isinstance(error, aiohttp.ClientHttpProxyError):
        return ("proxy_auth", False) if error.status == 407 else ("connect", error.status >= 500)
    if isinstance(error, ProxyError):
        code = error.error_code
        if code in (None, 2):
            return "proxy_auth", False
        if code in (7, 8):
            return "configuration", False
        return "connect", code in (1, 3, 4, 5, 6)
    if isinstance(error, (aiohttp.ConnectionTimeoutError, ProxyTimeoutError)):
        return "connect", True
    if isinstance(error, aiohttp.SocketTimeoutError):
        return "read", True
    if isinstance(error, TimeoutError):
        return "timeout", True
    if isinstance(error, (_DNSFailure, socket.gaierror, aiohttp.ClientConnectorDNSError)):
        return "dns", True
    if isinstance(error, aiohttp.ClientConnectorError):
        return "connect", True
    if isinstance(error, (ProxyConnectionError, ConnectionError)):
        return "connect", True
    if isinstance(error, (aiohttp.ClientPayloadError, aiohttp.ServerDisconnectedError,
                          aiohttp.ClientOSError, asyncio.IncompleteReadError)):
        return "read", True
    if isinstance(error, _ResponseError):
        return "response", False
    if isinstance(error, OSError):
        return "connect", True
    return "unknown", False


class Transport:
    """One immutable proxy route/session. Use as an async context manager.

    `alternate` tries endpoints in order until one succeeds; `verify` visits all
    endpoints and retains every valid IP without an equality requirement.
    Retries belong to each endpoint. Authentication/configuration/TLS failures
    stop the whole probe. The iterator never starts the next call until resumed.
    """

    def __init__(self, proxy_url: str, settings: TransportSettings | None = None):
        parsed = parse_proxy(proxy_url).proxy if isinstance(proxy_url, str) else None
        _require(parsed is not None)
        self._route = parsed
        self._spec = ProxySpec.from_url(parsed.url)
        self._settings = settings if settings is not None else TransportSettings()
        _require(type(self._settings) is TransportSettings)
        _require(not (parsed.protocol == "socks4" and self._settings.ip_family == "ipv6"))
        _check_literal_family(parsed.host, self._settings.ip_family)
        self._session = None
        self._closed = False
        self._counts = dict(logical_probes=0, actual_attempts=0, retries=0,
                            successful_attempts=0, failed_attempts=0, unknown_attempts=0)

    @property
    def proxy(self):
        return self._spec

    @property
    def settings(self):
        return self._settings

    @property
    def counts(self):
        return dict(self._counts)

    def metadata(self, *, endpoints: tuple[Endpoint, ...] = (), strategy: str = "alternate"):
        _require(type(endpoints) is tuple and all(type(e) is Endpoint for e in endpoints))
        _require(strategy in ("alternate", "verify"))
        route, settings = self._route, self._settings
        return dict(engine="aiohttp", engine_version=aiohttp.__version__,
                    aiohttp_socks_version=version("aiohttp-socks"),
                    python_socks_version=version("python-socks"),
                    protocol=route.protocol, proxy_scheme=route.scheme, dns_mode=route.dns_mode,
                    ip_family=settings.ip_family, connection_policy=settings.connection_policy,
                    target_family_policy="proxy" if route.dns_mode in ("remote", "proxy") else "local",
                    connect_timeout=settings.connect_timeout, read_timeout=settings.read_timeout,
                    total_timeout=settings.total_timeout, max_response_bytes=settings.max_response_bytes,
                    retries=settings.retries, retry_backoff=settings.retry_backoff,
                    trust_env=False, tls_verification=True, redirects=False,
                    implicit_retries=False, http_version="1.1", curl_compatibility=False,
                    endpoint_strategy=strategy,
                    endpoints=[dict(origin=e.origin, endpoint_id=e.endpoint_id) for e in endpoints])

    async def __aenter__(self):
        _require(self._session is None and not self._closed)
        route, settings = self._route, self._settings
        context = ssl.create_default_context()
        options = dict(ssl=context, force_close=settings.connection_policy == "fresh",
                       family=settings.family)
        if route.protocol.startswith("socks"):
            parts = urlsplit(route.url)
            connector = _SocksConnector(host=route.host, port=route.port,
                                       proxy_type=ProxyType.SOCKS4 if route.protocol == "socks4" else ProxyType.SOCKS5,
                                       username=unquote(parts.username) if parts.username else None,
                                       password=unquote(parts.password) if parts.password else None,
                                       rdns=route.dns_mode == "remote", **options)
        else:
            connector = aiohttp.TCPConnector(**options)
        self._session = aiohttp.ClientSession(
            connector=connector, trust_env=False, cookie_jar=aiohttp.DummyCookieJar(),
            auto_decompress=False, headers={"Accept-Encoding": "identity"},
            timeout=aiohttp.ClientTimeout(total=settings.total_timeout,
                                          connect=settings.connect_timeout,
                                          sock_connect=settings.connect_timeout,
                                          sock_read=settings.read_timeout,
                                          ceil_threshold=float("inf")),
            version=aiohttp.HttpVersion11)
        # aiohttp 3.13 retries idempotent requests internally, outside our journal.
        # This pinned private switch must stay covered by the dropped-GET test.
        self._session._retry_connection = False
        return self

    async def __aexit__(self, *exc):
        self._closed = True
        if self._session is not None:
            await self._session.close()

    async def _request(self, probe, endpoint, number, retry_number):
        started_at = datetime.now(timezone.utc)
        started = time.monotonic()
        status, stage, retryable, ip, cancelled = None, None, False, None, False
        self._counts["actual_attempts"] += 1
        self._counts["retries"] += retry_number > 0
        try:
            async with self._session.get(
                    endpoint.url, proxy=self._route.url if self._route.protocol in ("http", "https") else None,
                    allow_redirects=False) as response:
                status = response.status
                if status == 407:
                    stage = "proxy_auth"
                elif not 200 <= status < 300:
                    stage, retryable = "http", status in (408, 425, 429, 500, 502, 503, 504)
                else:
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(min(8192, self.settings.max_response_bytes + 1)):
                        body.extend(chunk)
                        if len(body) > self.settings.max_response_bytes:
                            raise _ResponseError()
                    ip = _extract_ip(body)
        except asyncio.CancelledError:
            self._counts["unknown_attempts"] += 1
            stage, cancelled = "cancelled", True
        except Exception as error:
            stage, retryable = _classify(error)
        attempt = Attempt(run_id=probe.run_id, probe_id=probe.probe_id,
                          attempt_id="attempt-" + uuid4().hex, proxy_id=self.proxy.proxy_id,
                          endpoint=endpoint.origin, endpoint_id=endpoint.endpoint_id,
                          attempt_number=number, started_at=started_at,
                          duration_seconds=time.monotonic() - started,
                          success=None if cancelled else ip is not None, http_status=status, error_stage=stage,
                          engine="aiohttp", engine_version=aiohttp.__version__,
                          protocol=self._route.protocol, dns_mode=self._route.dns_mode,
                          ip_family=self.settings.ip_family, connection_policy=self.settings.connection_policy)
        observation = None if ip is None else Observation(
            run_id=probe.run_id, attempt_id=attempt.attempt_id, proxy_id=self.proxy.proxy_id,
            egress_ip=ip, observed_at=datetime.now(timezone.utc))
        result = AttemptResult(attempt, observation, retryable, retry_number)
        if cancelled:
            raise TransportCancelledError(result) from None
        self._counts["successful_attempts" if ip is not None else "failed_attempts"] += 1
        return result

    async def probe(self, probe: Probe, endpoints: tuple[Endpoint, ...], *, strategy: str = "alternate",
                    before_attempt=None, on_start=None):
        _require(self._session is not None and not self._closed)
        _require(type(probe) is Probe and probe.proxy_id == self.proxy.proxy_id)
        _require(type(endpoints) is tuple and len(endpoints) > 0
                 and all(type(endpoint) is Endpoint for endpoint in endpoints))
        _require(strategy in ("alternate", "verify") and probe.endpoint == endpoints[0].origin
                 and (probe.endpoint_id is None or probe.endpoint_id == endpoints[0].endpoint_id))
        if self._route.dns_mode == "local":
            for endpoint in endpoints:
                family = "ipv4" if self._route.protocol == "socks4" else self.settings.ip_family
                _check_literal_family(urlsplit(endpoint.url).hostname, family)
        self._counts["logical_probes"] += 1
        number = 0
        for endpoint in endpoints:
            for retry in range(self.settings.retries + 1):
                if retry:
                    await asyncio.sleep(self.settings.retry_backoff)
                # Scheduler-owned global limits apply immediately before every
                # engine call, including retries and secondary endpoints.
                if before_attempt is not None and not await before_attempt():
                    return
                number += 1
                identity = "attempt-" + uuid4().hex
                if on_start is not None:
                    intent = Attempt(
                        run_id=probe.run_id, probe_id=probe.probe_id, attempt_id=identity,
                        proxy_id=self.proxy.proxy_id, endpoint=endpoint.origin, endpoint_id=endpoint.endpoint_id,
                        attempt_number=number, started_at=datetime.now(timezone.utc),
                        engine="aiohttp", engine_version=aiohttp.__version__,
                        protocol=self.proxy.protocol, dns_mode=self.proxy.dns_mode,
                        ip_family=self.settings.ip_family, connection_policy=self.settings.connection_policy)
                    # Once admitted, the durable intent is conservatively charged
                    # even if cancellation/crash prevents the actual socket call.
                    await on_start(intent, retry)
                def identify(result):
                    return replace(result, attempt=replace(result.attempt, attempt_id=identity),
                                   observation=replace(result.observation, attempt_id=identity)
                                   if result.observation else None)
                try:
                    result = identify(await self._request(probe, endpoint, number, retry))
                except TransportCancelledError as error:
                    raise TransportCancelledError(identify(error.result)) from None
                yield result
                if result.attempt.error_stage in ("configuration", "proxy_auth", "tls"):
                    return
                if result.observation is not None:
                    if strategy == "alternate":
                        return
                    break
                if not result.retryable:
                    break
