"""Read-only pool loading and schema-v1, credential-safe provenance.

Locations and routing URLs are private. Public records retain hashes, source
labels and line membership, never source paths, URL queries or account names.
Loading is explicit and refresh returns a new value; it never writes input.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from typing import ClassVar
from urllib.parse import urlsplit

import aiohttp

from .contracts import Record, ProxySpec, RunConfig, _require, _token, _proxy_id, _utc
from .proxy_parser import PROXY_SCHEMES, parse_proxy
from .utils import ConfigurationError, get_ssl_context


class SourceError(ConfigurationError):
    """Safe configuration/read failure; external exception text is discarded."""


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _digest(value):
    _require(type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None)


@dataclass(frozen=True, kw_only=True)
class SourceConfig:
    source_id: str
    kind: str
    location: str = field(repr=False)
    default_scheme: str = "http"
    credential_ref: str | None = field(default=None, repr=False)

    def __post_init__(self):
        try:
            _token(self.source_id)
            _require(self.kind in {"file", "stdin", "url"})
            _require(type(self.location) is str and bool(self.location))
            _require(self.default_scheme in PROXY_SCHEMES)
            if self.credential_ref is not None:
                _token(self.credential_ref)
            if self.kind == "stdin":
                _require(self.location == "-")
            if self.kind == "url":
                parts = urlsplit(self.location)
                _require(parts.scheme in {"http", "https"} and parts.hostname is not None
                         and parts.username is None and parts.password is None
                         and not parts.fragment and not any(c.isspace() for c in self.location))
                _require(parts.port is None or 1 <= parts.port <= 65535)
        except (TypeError, ValueError):
            raise SourceError("Invalid source configuration.") from None


@dataclass(frozen=True, kw_only=True)
class PoolConfig:
    pool_id: str
    sources: tuple[SourceConfig, ...]
    provider_label: str | None = None
    zone_label: str | None = None

    def __post_init__(self):
        try:
            for value in (self.pool_id, self.provider_label, self.zone_label):
                if value is not None:
                    _token(value)
            _require(self.pool_id is not None and type(self.sources) is tuple and bool(self.sources))
            _require(all(type(source) is SourceConfig for source in self.sources))
            _require(len({source.source_id for source in self.sources}) == len(self.sources))
            _require(sum(source.kind == "stdin" for source in self.sources) <= 1)
        except (TypeError, ValueError, AttributeError):
            raise SourceError("Invalid pool configuration.") from None

    @classmethod
    def from_dict(cls, data, *, base_path=Path(".")):
        """Strict private JSON configuration; relative files resolve beside it."""
        try:
            _require(type(data) is dict and type(data.get("schema_version")) is int
                     and data["schema_version"] == 1)
            _require(not (set(data) - {"schema_version", "pool_id", "sources", "provider_label", "zone_label"}))
            _require(type(data.get("sources")) is list)
            sources = []
            for item in data["sources"]:
                _require(type(item) is dict)
                source = SourceConfig(**item)
                if source.kind == "file":
                    source = SourceConfig(**{**item, "location": str(base_path / source.location)})
                sources.append(source)
            return cls(**{k: v for k, v in data.items() if k not in {"sources", "schema_version"}},
                       sources=tuple(sources))
        except (ValueError, TypeError):
            raise SourceError("Invalid pool configuration.") from None


@dataclass(kw_only=True)
class SourceAccess:
    """Per-run exact URL grants with a shared, consumed GET budget.

    A caller supplies this only after authorization. No redirects, retries or
    environment routing are allowed. Each request has a total wall-time limit.
    """

    run_id: str
    allowed_urls: frozenset[str] = field(repr=False)
    max_requests: int
    timeout_seconds: float = 10
    requests_used: int = field(default=0, init=False)

    def __post_init__(self):
        try:
            _token(self.run_id)
            _require(type(self.allowed_urls) is frozenset
                     and all(type(url) is str for url in self.allowed_urls))
            _require(type(self.max_requests) is int and self.max_requests >= 0)
            _require(type(self.timeout_seconds) in {int, float}
                     and math.isfinite(self.timeout_seconds) and self.timeout_seconds > 0)
        except (TypeError, ValueError):
            raise SourceError("Invalid source access scope.") from None

    def consume(self, location):
        if location not in self.allowed_urls or self.requests_used >= self.max_requests:
            raise SourceError("URL source is outside the authorized request scope.")
        self.requests_used += 1


@dataclass(frozen=True, kw_only=True)
class SourceSnapshot(Record):
    record_type: ClassVar[str] = "source_snapshot"
    source_id: str
    kind: str
    locator_fingerprint: str
    raw_fingerprint: str
    read_at: datetime
    size_bytes: int
    line_count: int

    def _validate(self):
        _token(self.source_id)
        _require(self.kind in {"file", "stdin", "url"})
        _digest(self.locator_fingerprint)
        _digest(self.raw_fingerprint)
        _utc(self.read_at)
        _require(self.size_bytes >= 0 and self.line_count >= 0)


@dataclass(frozen=True, kw_only=True)
class SourceLine(Record):
    """Every input line, including duplicates, ignored lines and parse errors."""

    record_type: ClassVar[str] = "source_line"
    source_id: str
    line_number: int
    status: str
    code: str | None = None
    proxy_id: str | None = None
    gateway_id: str | None = None
    credential_ref_id: str | None = None
    duplicate_source_id: str | None = None
    duplicate_line_number: int | None = None

    def _validate(self):
        _token(self.source_id)
        _require(self.line_number > 0 and self.status in {"valid", "invalid", "skipped"})
        if self.code is not None:
            _token(self.code)
        for value in (self.proxy_id, self.gateway_id):
            if value is not None:
                _proxy_id(value)
        if self.credential_ref_id is not None:
            _digest(self.credential_ref_id)
        if self.status == "valid":
            _require(self.proxy_id is not None and self.gateway_id is not None and self.code is None)
        else:
            _require(self.proxy_id is None and self.gateway_id is None
                     and self.credential_ref_id is None and self.code is not None)
        _require((self.duplicate_source_id is None) == (self.duplicate_line_number is None))
        if self.duplicate_source_id is not None:
            _token(self.duplicate_source_id)
            _require(self.status == "valid" and self.duplicate_line_number > 0)


@dataclass(frozen=True, kw_only=True)
class PoolSnapshot(Record):
    record_type: ClassVar[str] = "pool_snapshot"
    pool_id: str
    provider_label: str | None
    zone_label: str | None
    sources: tuple[SourceSnapshot, ...]
    lines: tuple[SourceLine, ...]
    proxies: tuple[ProxySpec, ...]
    membership_fingerprint: str
    credential_fingerprint: str
    configuration_fingerprint: str

    def _validate(self):
        for value in (self.pool_id, self.provider_label, self.zone_label):
            if value is not None:
                _token(value)
        for value in (self.membership_fingerprint, self.credential_fingerprint, self.configuration_fingerprint):
            _digest(value)
        _require(bool(self.sources) and len({source.source_id for source in self.sources}) == len(self.sources))
        _require(sum(source.line_count for source in self.sources) == len(self.lines))
        _require([(line.source_id, line.line_number) for line in self.lines] ==
                 [(source.source_id, number) for source in self.sources
                  for number in range(1, source.line_count + 1)])
        valid = [line for line in self.lines if line.status == "valid"]
        _require([line.proxy_id for line in valid] == [proxy.proxy_id for proxy in self.proxies])
        first = {}
        for line in valid:
            duplicate = first.get(line.proxy_id)
            _require((line.duplicate_source_id, line.duplicate_line_number) ==
                     (duplicate if duplicate else (None, None)))
            first.setdefault(line.proxy_id, (line.source_id, line.line_number))
        _require(self.membership_fingerprint == _fingerprint(sorted(line.gateway_id for line in valid)))
        _require(self.credential_fingerprint == _fingerprint(sorted(
            (line.gateway_id, line.proxy_id, line.credential_ref_id or "") for line in valid)))
        _require(self.configuration_fingerprint == _fingerprint([self.pool_id, self.provider_label, self.zone_label]))

    @property
    def duplicate_count(self):
        return sum(line.duplicate_source_id is not None for line in self.lines)

    @property
    def invalid_count(self):
        return sum(line.status == "invalid" for line in self.lines)

    @property
    def skipped_count(self):
        return sum(line.status == "skipped" for line in self.lines)


@dataclass(frozen=True)
class LoadedPool:
    snapshot: PoolSnapshot
    routing_urls: tuple[str, ...] = field(repr=False)


def sampling_fingerprint(config: RunConfig) -> str:
    """Compare settings independently of run ID, pool labels and assignments."""
    return _fingerprint({k: v for k, v in config.to_dict().items()
                         if k not in {"run_id", "pool_id", "proxy_ids"}})


async def _read_source(source, *, stdin, access, max_bytes):
    try:
        if source.kind == "url":
            if access is None:
                raise SourceError("URL source requires an explicit run access scope.")
            access.consume(source.location)
            timeout = aiohttp.ClientTimeout(total=access.timeout_seconds)
            async with aiohttp.ClientSession(timeout=timeout, trust_env=False,
                                             auto_decompress=False, cookie_jar=aiohttp.DummyCookieJar()) as session:
                # aiohttp's pinned version otherwise retries disconnected GETs.
                session._retry_connection = False
                async with session.get(source.location, allow_redirects=False,
                                       ssl=get_ssl_context(), headers={"Accept-Encoding": "identity"}) as response:
                    if response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
                        raise SourceError("URL source did not return an uncompressed HTTP 200 response.")
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        body.extend(chunk)
                        if len(body) > max_bytes:
                            raise SourceError("Source exceeds the configured byte limit.")
                    return bytes(body)
        if source.kind == "file":
            with open(source.location, "rb") as stream:
                return stream.read(max_bytes + 1)
        stream = stdin if stdin is not None else sys.stdin.buffer
        body = stream.read(max_bytes + 1)
        return body.encode("utf-8") if isinstance(body, str) else body
    except SourceError:
        raise
    except (OSError, UnicodeError, ValueError, aiohttp.ClientError, TimeoutError):
        raise SourceError("Cannot read source; no input was overwritten.") from None


async def load_pool(config: PoolConfig, *, stdin=None, access: SourceAccess | None = None,
                    max_bytes: int = 16 * 1024 * 1024) -> LoadedPool:
    """Read fresh inputs atomically into memory; never cache or overwrite files.

    Invalid lines remain public diagnostics. Consumers must reject them before
    measurements. Source failures return no partial replacement snapshot.
    """
    if type(max_bytes) is not int or max_bytes < 1:
        raise SourceError("Source byte limit must be positive.")
    # Check the whole URL scope before reading any source or consuming stdin.
    urls = [s.location for s in config.sources if s.kind == "url"]
    if urls and (access is None or any(url not in access.allowed_urls for url in urls)
                 or len(urls) > access.max_requests - access.requests_used):
        raise SourceError("URL source is outside the authorized request scope.")
    snapshots, lines, specs, routing = [], [], [], []
    first = {}
    for source in config.sources:
        raw = await _read_source(source, stdin=stdin, access=access, max_bytes=max_bytes)
        if len(raw) > max_bytes:
            raise SourceError("Source exceeds the configured byte limit.")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeError:
            raise SourceError("Source must contain UTF-8 text.") from None
        input_lines = text.splitlines()
        locator = str(Path(source.location).resolve()) if source.kind == "file" else source.location
        snapshots.append(SourceSnapshot(source_id=source.source_id, kind=source.kind,
                                       locator_fingerprint=_fingerprint([source.kind, locator]),
                                       raw_fingerprint=hashlib.sha256(raw).hexdigest(),
                                       read_at=datetime.now(timezone.utc), size_bytes=len(raw),
                                       line_count=len(input_lines)))
        for number, line in enumerate(input_lines, 1):
            result = parse_proxy(line, source.default_scheme, line_number=number)
            fields = dict(source_id=source.source_id, line_number=number, status=result.status)
            if result.proxy is None:
                lines.append(SourceLine(**fields, code=result.diagnostic.code))
                continue
            parsed = result.proxy
            spec = ProxySpec.from_url(parsed.url)
            host = f"[{parsed.host}]" if ":" in parsed.host else parsed.host
            gateway_id = ProxySpec.from_url(f"{parsed.scheme}://{host}:{parsed.port}").proxy_id
            ref_id = _fingerprint(source.credential_ref) if source.credential_ref is not None else None
            duplicate = first.get(spec.proxy_id)
            first.setdefault(spec.proxy_id, (source.source_id, number))
            lines.append(SourceLine(**fields, proxy_id=spec.proxy_id, gateway_id=gateway_id,
                                    credential_ref_id=ref_id,
                                    duplicate_source_id=duplicate[0] if duplicate else None,
                                    duplicate_line_number=duplicate[1] if duplicate else None))
            specs.append(spec)
            routing.append(parsed.url)
    valid = [line for line in lines if line.status == "valid"]
    snapshot = PoolSnapshot(pool_id=config.pool_id, provider_label=config.provider_label,
                            zone_label=config.zone_label, sources=tuple(snapshots), lines=tuple(lines),
                            proxies=tuple(specs),
                            membership_fingerprint=_fingerprint(sorted(line.gateway_id for line in valid)),
                            credential_fingerprint=_fingerprint(sorted(
                                (line.gateway_id, line.proxy_id, line.credential_ref_id or "") for line in valid)),
                            configuration_fingerprint=_fingerprint([config.pool_id, config.provider_label, config.zone_label]))
    return LoadedPool(snapshot, tuple(routing))


def add_source_arguments(parser):
    parser.add_argument("proxy_file_name", nargs="?", help="Proxy path or '-' for stdin; bare names fall back to proxy/")
    parser.add_argument("--source-config", metavar="PATH", help="Private schema-v1 pool JSON configuration")
    parser.add_argument("--allow-source-url", metavar="SOURCE_ID", action="append", default=[],
                        help="Authorize one bounded GET of this configured URL source for this invocation")
    parser.add_argument("--inspect-input", action="store_true",
                        help="Print a public pool snapshot and exit before proxy measurements")


async def load_cli_pool(args, *, legacy_directory=Path("proxy"), output_paths=()):
    """Shared input boundary for installed and filename-based entry scripts."""
    if bool(args.proxy_file_name) == bool(args.source_config):
        raise SourceError("Choose a proxy input path or --source-config.")
    if args.source_config:
        try:
            path = Path(args.source_config)
            config = PoolConfig.from_dict(json.loads(path.read_text(encoding="utf-8")), base_path=path.parent)
        except (OSError, UnicodeError, ValueError):
            raise SourceError("Cannot load pool configuration.") from None
    else:
        name = args.proxy_file_name
        path = Path(name)
        if name != "-" and name == path.name and not path.exists():
            path = legacy_directory / path
        config = PoolConfig(pool_id="pool-default", sources=(SourceConfig(
            source_id="input", kind="stdin" if name == "-" else "file",
            location="-" if name == "-" else str(path), default_scheme=args.proxy_type),))
    if not args.inspect_input:
        try:
            inputs = {Path(source.location).resolve() for source in config.sources if source.kind == "file"}
            if args.source_config:
                inputs.add(Path(args.source_config).resolve())
            if inputs.intersection(Path(path).resolve() for path in output_paths):
                raise SourceError("Input/configuration path conflicts with a CLI output path.")
        except OSError:
            raise SourceError("Cannot resolve source paths.") from None
    grants = set(args.allow_source_url)
    url_sources = {source.source_id: source.location for source in config.sources if source.kind == "url"}
    if grants - url_sources.keys():
        raise SourceError("URL grant must name a configured URL source.")
    access = SourceAccess(run_id="cli-source", allowed_urls=frozenset(url_sources[key] for key in grants),
                          max_requests=len(grants)) if grants else None
    loaded = await load_pool(config, access=access)
    if loaded.snapshot.invalid_count:
        raise SourceError("Proxy source contains invalid lines; inspect with the source API.")
    if not loaded.routing_urls:
        raise SourceError("Proxy list is empty.")
    return loaded
