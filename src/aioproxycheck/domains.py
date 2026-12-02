"""Proxy-only domain diagnostics with bounded workers and a separate JSONL journal.

Domain records never create egress observations. Public target IDs fingerprint
private paths/queries; reproducing selection requires the original input file.
A missing terminal record leaves a crash prefix explicitly incomplete.
"""

import asyncio
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from importlib.metadata import version
import hashlib
import json
import os
from pathlib import Path
import random
import re
import secrets
import time
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import aiohttp

from .transport import Endpoint, Transport, TransportSettings, _check_literal_family, _classify
from .utils import public_proxy


def normalize_target(value):
    """Default bare hosts to HTTPS; never downgrade or prepend to a full URL."""
    try:
        if not isinstance(value, str) or not value.strip():
            raise ValueError()
        value = value.strip()
        if any(c.isspace() or ord(c) < 32 or c == '\\' for c in value):
            raise ValueError()
        has_scheme = re.match(r'^[A-Za-z][A-Za-z0-9+.-]*://', value) is not None
        parts = urlsplit(value if has_scheme else 'https://' + value)
        if parts.scheme.lower() not in ('http', 'https') or not parts.hostname:
            raise ValueError()
        host = parts.hostname.encode('idna').decode('ascii').lower()
        host = f'[{host}]' if ':' in host else host
        authority = host + (f':{parts.port}' if parts.port is not None else '')
        if (parts.username is not None or parts.password is not None or parts.fragment
                or parts.netloc.endswith(':')):
            raise ValueError()
        url = urlunsplit((parts.scheme.lower(), authority, parts.path, parts.query, ''))
        Endpoint(url)  # Validate host and port without resolving either.
        return url
    except (ValueError, UnicodeError, TypeError, AttributeError):
        raise ValueError('Invalid domain target configuration.') from None


@dataclass(frozen=True)
class DomainSelection:
    targets: tuple[str, ...] = field(repr=False)
    seed: int
    mode: str

    def metadata(self):
        return dict(seed=self.seed, mode=self.mode,
                    selected_targets=[dict(endpoint_id=Endpoint(t).endpoint_id,
                                           origin=Endpoint(t).origin) for t in self.targets])


def select_targets(targets, count='all', *, seed=None):
    normalized = tuple(normalize_target(t) for t in targets)
    if not normalized or (seed is not None and type(seed) is not int):
        raise ValueError('Invalid domain selection.')
    seed = secrets.randbits(64) if seed is None else seed
    if count == 'all':
        return DomainSelection(normalized, seed, 'all')
    try:
        number = int(count)
        if number < 1:
            raise ValueError()
    except (ValueError, TypeError):
        raise ValueError('Invalid domain selection.') from None
    chosen = tuple(random.Random(seed).sample(normalized, min(number, len(normalized))))
    return DomainSelection(chosen, seed, 'random')


@dataclass(frozen=True, kw_only=True)
class DomainCriteria:
    statuses: tuple[int, ...] = tuple(range(200, 300))
    contains: bytes | None = field(default=None, repr=False)

    def __post_init__(self):
        if (not isinstance(self.statuses, tuple) or not self.statuses
                or any(type(s) is not int or not 100 <= s <= 599 for s in self.statuses)
                or (self.contains is not None and (not isinstance(self.contains, bytes) or not self.contains))):
            raise ValueError('Invalid domain response criteria.')

    def metadata(self):
        return dict(expected_statuses=list(self.statuses),
                    contains_sha256=hashlib.sha256(self.contains).hexdigest() if self.contains else None)


class DomainCancelled(asyncio.CancelledError):
    def __init__(self, result):
        super().__init__('Domain attempt cancelled; outcome unknown.')
        self.result = result


class DomainTransport(Transport):
    """Share the verified route/session policy; perform exactly one call per pair."""

    async def diagnose(self, target, criteria=None):
        endpoint = Endpoint(normalize_target(target))
        criteria = criteria or DomainCriteria()
        if self._route.dns_mode == 'local':
            family = 'ipv4' if self._route.protocol == 'socks4' else self.settings.ip_family
            _check_literal_family(urlsplit(endpoint.url).hostname, family)
        if self._session is None or self._closed:
            raise ValueError('Domain transport is not open.')
        status, stage, expected, cancelled = None, None, None, False
        reachable, tls = None, None
        started_at, started = datetime.now(timezone.utc), time.monotonic()
        try:
            async with self._session.get(
                    url=endpoint.url,
                    proxy=self._route.url if self._route.protocol in ('http', 'https') else None,
                    allow_redirects=False) as response:
                status = response.status
                if status == 407:
                    stage, expected = 'proxy_auth', False
                else:
                    reachable = True
                    tls = True if endpoint.url.startswith('https:') else None
                    if status not in criteria.statuses:
                        stage, expected = 'http', False
                    else:
                        if criteria.contains is not None:
                            body = bytearray()
                            async for chunk in response.content.iter_chunked(min(8192, self.settings.max_response_bytes + 1)):
                                body.extend(chunk)
                                if len(body) > self.settings.max_response_bytes:
                                    stage = 'response_size'
                                    break
                            expected = criteria.contains in body if stage is None else False
                        else:
                            expected = True
                        if expected is False and stage is None:
                            stage = 'expected_response'
        except asyncio.CancelledError:
            stage, cancelled = 'cancelled', True
        except Exception as error:
            stage, _ = _classify(error)
            if stage == 'tls':
                tls = False
            if isinstance(error, aiohttp.ClientHttpProxyError):
                status = error.status
        success = None if cancelled else expected is True and stage is None
        result = dict(schema_version=1, record_type='domain_result',
                      attempt_id='domain-attempt-' + uuid4().hex,
                      proxy_id=self.proxy.proxy_id, proxy=public_proxy(self._route.url),
                      endpoint_id=endpoint.endpoint_id, url=endpoint.origin,
                      started_at=started_at.isoformat(), duration_seconds=time.monotonic() - started,
                      connection_reachable=reachable, tls_verified=tls,
                      status_code=status, expected_response=expected, status=success,
                      error_stage=stage, engine='aiohttp', engine_version=aiohttp.__version__,
                      protocol=self.proxy.protocol, dns_mode=self.proxy.dns_mode,
                      ip_family=self.settings.ip_family, connection_policy=self.settings.connection_policy,
                      message=f'HTTP {status}' if stage in (None, 'http', 'proxy_auth') and status else stage)
        if cancelled:
            raise DomainCancelled(result) from None
        return result


async def run_domain_checks(proxies, domains, max_concurrency, output_file, *,
                            selection=None, criteria=None, settings=None):
    """Stream O(concurrency) pair tasks/results, fsync each record, return counters.

    Exclusive creation protects earlier evidence. Selection/settings are written
    before any request; cancellation drains all workers before the terminal.
    """
    if type(max_concurrency) is not int or max_concurrency < 1:
        raise ValueError('Invalid domain concurrency.')
    selection = selection or select_targets(domains)
    criteria = criteria or DomainCriteria()
    settings = settings or TransportSettings(retries=0)
    # Domain requests deliberately have no retries; this journal counts pairs.
    if settings.retries != 0:
        raise ValueError('Domain diagnostics require retries=0.')
    pairs = ((proxy, target) for proxy in proxies for target in selection.targets)
    counters = dict(started=0, completed=0, successful=0, failed=0, unknown=0)
    run_id = 'domain-run-' + uuid4().hex
    with Path(output_file).open('x', encoding='utf-8') as journal:
        def append(record):
            journal.write(json.dumps(dict(record, run_id=run_id), sort_keys=True) + '\n')
            journal.flush()
            os.fsync(journal.fileno())

        append(dict(schema_version=1, record_type='domain_run',
                    started_at=datetime.now(timezone.utc).isoformat(),
                    selection=selection.metadata(), criteria=criteria.metadata(),
                    concurrency=max_concurrency,
                    transport=dict(asdict(settings), engine='aiohttp', engine_version=aiohttp.__version__,
                                   aiohttp_socks_version=version('aiohttp-socks'),
                                   python_socks_version=version('python-socks'), tls_verification=True,
                                   trust_env=False, redirects=False, implicit_retries=False,
                                   http_version='1.1')))

        def finish(result, pair_id):
            append(dict(result, pair_id=pair_id))
            counters['completed'] += 1
            counters['unknown' if result['status'] is None else
                     'successful' if result['status'] else 'failed'] += 1

        async def worker():
            for proxy, target in pairs:
                async with DomainTransport(proxy, settings) as transport:
                    pair_id = 'domain-pair-' + uuid4().hex
                    append(dict(schema_version=1, record_type='domain_start', pair_id=pair_id,
                                proxy_id=transport.proxy.proxy_id, endpoint_id=Endpoint(target).endpoint_id,
                                started_at=datetime.now(timezone.utc).isoformat()))
                    counters['started'] += 1
                    try:
                        finish(await transport.diagnose(target, criteria), pair_id)
                    except DomainCancelled as error:
                        finish(error.result, pair_id)
                        raise

        tasks = [asyncio.create_task(worker()) for _ in range(max_concurrency)]
        disposition = 'interrupted'
        try:
            await asyncio.gather(*tasks)
            disposition = 'completed'
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            counters['unknown'] += counters['started'] - counters['completed']
            append(dict(schema_version=1, record_type='domain_terminal',
                        disposition=disposition, finished_at=datetime.now(timezone.utc).isoformat(),
                        **counters))
    return dict(counters, disposition=disposition, run_id=run_id)
