"""Schema-v1 public records, independent of network engines and persistence.

Wall times are UTC evidence; durations come from a monotonic clock. Missing
historical metadata stays None. Private routing URLs belong to the caller and
are never fields of these records. Errors deliberately omit rejected values.
"""

from dataclasses import dataclass, fields
from datetime import datetime, timedelta
import hashlib
import ipaddress
import json
import math
import re
from types import UnionType
from typing import ClassVar, Self, get_args, get_origin, get_type_hints
from urllib.parse import urlsplit

from .proxy_parser import parse_proxy

SCHEMA_VERSION = 1


class ContractError(ValueError):
    """Credential-safe validation failure at the public record boundary."""


def _require(condition):
    if not condition:
        raise ContractError("Invalid measurement record.")


def _token(value):
    _require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value) is not None)


def _proxy_id(value):
    _require(isinstance(value, str) and re.fullmatch(r"proxy-[0-9a-f]{16}", value) is not None)


def _choice(value, choices):
    _require(value in choices)


def _duration(value):
    _require(value is None or (math.isfinite(value) and value >= 0))


def _utc(value):
    _require(value is None or (value.tzinfo is not None and value.utcoffset() == timedelta(0)))


def _endpoint(value):
    """Public endpoint origins only; secret-bearing paths/queries stay private."""
    try:
        parts = urlsplit(value)
        parsed = parse_proxy(f"{parts.scheme}://{parts.netloc}:{443 if parts.scheme == 'https' else 80}"
                             if parts.port is None else f"{parts.scheme}://{parts.netloc}")
        _require(parts.scheme in {"http", "https"} and parsed.proxy is not None
                 and parts.username is None and parts.password is None
                 and parts.path in {"", "/"} and not parts.query and not parts.fragment
                 and not any(c.isspace() or ord(c) < 32 for c in value))
    except (ValueError, TypeError):
        raise ContractError("Invalid measurement record.") from None


def _typed(value, annotation, *, decoding=False):
    """Strict recursive types; bool never substitutes for numeric fields."""
    if get_origin(annotation) is UnionType:
        for option in get_args(annotation):
            try:
                return _typed(value, option, decoding=decoding)
            except ContractError:
                pass
        raise ContractError("Invalid measurement record.")
    if annotation is type(None):
        _require(value is None)
    elif get_origin(annotation) is tuple:
        _require(type(value) in ((list, tuple) if decoding else (tuple,)))
        return tuple(_typed(item, get_args(annotation)[0], decoding=decoding) for item in value)
    elif annotation is datetime:
        if decoding and isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                raise ContractError("Invalid measurement record.") from None
        _require(type(value) is datetime)
        _utc(value)
    elif isinstance(annotation, type) and issubclass(annotation, Record):
        if decoding:
            return annotation.from_dict(value)
        _require(type(value) is annotation)
    elif annotation is float:
        _require(type(value) in (int, float) and math.isfinite(value))
    else:
        _require(type(value) is annotation)
    return value


def _encode(value):
    if isinstance(value, Record):
        return value.to_dict()
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, tuple):
        return [_encode(item) for item in value]
    return value


@dataclass(frozen=True, kw_only=True)
class Record:
    """Strict tagged records; schema changes require an explicit migration."""

    schema_version: int = SCHEMA_VERSION
    record_type: ClassVar[str]

    def __post_init__(self):
        try:
            annotations = get_type_hints(type(self))
            for field in fields(self):
                _typed(getattr(self, field.name), annotations[field.name])
            _require(self.schema_version == SCHEMA_VERSION)
            self._validate()
        except (ValueError, TypeError, OverflowError):
            raise ContractError("Invalid measurement record.") from None

    def _validate(self):
        pass

    def to_dict(self) -> dict:
        return {"record_type": self.record_type,
                **{field.name: _encode(getattr(self, field.name)) for field in fields(self)}}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), allow_nan=False)

    @classmethod
    def from_dict(cls, data: dict) -> Self:
        _require(type(data) is dict and data.get("record_type") == cls.record_type
                 and type(data.get("schema_version")) is int and data["schema_version"] == SCHEMA_VERSION)
        annotations = get_type_hints(cls)
        names = {field.name for field in fields(cls)}
        _require(not (set(data) - names - {"record_type"}))
        try:
            return cls(**{key: _typed(value, annotations[key], decoding=True)
                          for key, value in data.items() if key != "record_type"})
        except (TypeError, OverflowError):
            raise ContractError("Invalid measurement record.") from None

    @classmethod
    def from_json(cls, text: str) -> Self:
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            raise ContractError("Invalid measurement record.") from None
        return cls.from_dict(data)


@dataclass(frozen=True, kw_only=True)
class ProxySpec(Record):
    """Gateway identity, never an observed egress or provider inventory claim."""

    record_type: ClassVar[str] = "proxy_spec"
    proxy_id: str
    gateway_host: str
    gateway_port: int
    scheme: str
    protocol: str
    dns_mode: str

    def _validate(self):
        _proxy_id(self.proxy_id)
        host = f"[{self.gateway_host}]" if ":" in self.gateway_host else self.gateway_host
        parsed = parse_proxy(f"{self.scheme}://{host}:{self.gateway_port}").proxy
        _require(parsed is not None and parsed.host == self.gateway_host
                 and parsed.scheme == self.scheme and parsed.protocol == self.protocol
                 and parsed.dns_mode == self.dns_mode)

    @classmethod
    def from_url(cls, url: str, default_proxy_type: str = "http") -> Self:
        _require(type(url) is str and type(default_proxy_type) is str)
        parsed = parse_proxy(url, default_proxy_type).proxy
        _require(parsed is not None)
        return cls(proxy_id="proxy-" + hashlib.sha256(parsed.url.encode()).hexdigest()[:16],
                   gateway_host=parsed.host, gateway_port=parsed.port, scheme=parsed.scheme,
                   protocol=parsed.protocol, dns_mode=parsed.dns_mode)


@dataclass(frozen=True, kw_only=True)
class RunConfig(Record):
    """Measurement settings; absent legacy settings remain unknown."""

    record_type: ClassVar[str] = "run_config"
    run_id: str
    proxy_ids: tuple[str, ...]
    endpoints: tuple[str, ...]
    pool_id: str | None = None
    engine: str | None = None
    engine_version: str | None = None
    dns_mode: str | None = None
    ip_family: str | None = None
    connection_policy: str | None = None
    concurrency: int | None = None
    retries: int | None = None
    timeout_seconds: float | None = None
    max_requests: int | None = None

    def _validate(self):
        _token(self.run_id)
        for value in (self.pool_id, self.engine, self.engine_version):
            if value is not None:
                _token(value)
        for value in self.proxy_ids:
            _proxy_id(value)
        for value in self.endpoints:
            _endpoint(value)
        _transport(self)
        for value in (self.concurrency, self.max_requests):
            _require(value is None or value > 0)
        _require(self.retries is None or self.retries >= 0)
        _duration(self.timeout_seconds)
        _require(self.timeout_seconds is None or self.timeout_seconds > 0)


def _transport(record):
    for name, choices in (("dns_mode", {"local", "remote", "proxy"}),
                          ("ip_family", {"ipv4", "ipv6", "auto"}),
                          ("connection_policy", {"fresh", "reuse"})):
        value = getattr(record, name)
        if value is not None:
            _choice(value, choices)


@dataclass(frozen=True, kw_only=True)
class Probe(Record):
    """One logical check; retries are separate Attempt records."""

    record_type: ClassVar[str] = "probe"
    run_id: str
    probe_id: str
    proxy_id: str
    endpoint: str
    scheduled_at: datetime | None = None
    endpoint_id: str | None = None

    def _validate(self):
        _token(self.run_id)
        _token(self.probe_id)
        _proxy_id(self.proxy_id)
        _endpoint(self.endpoint)
        _utc(self.scheduled_at)
        if self.endpoint_id is not None:
            _token(self.endpoint_id)


@dataclass(frozen=True, kw_only=True)
class Attempt(Record):
    """An actual request, including failed retries and historical unknowns."""

    record_type: ClassVar[str] = "attempt"
    run_id: str
    probe_id: str
    attempt_id: str
    proxy_id: str
    endpoint: str
    attempt_number: int | None = None
    started_at: datetime | None = None
    duration_seconds: float | None = None
    success: bool | None = None
    http_status: int | None = None
    error_stage: str | None = None
    engine: str | None = None
    engine_version: str | None = None
    protocol: str | None = None
    dns_mode: str | None = None
    ip_family: str | None = None
    connection_policy: str | None = None
    endpoint_id: str | None = None

    def _validate(self):
        for value in (self.run_id, self.probe_id, self.attempt_id):
            _token(value)
        _proxy_id(self.proxy_id)
        _endpoint(self.endpoint)
        for value in (self.engine, self.engine_version, self.endpoint_id):
            if value is not None:
                _token(value)
        _transport(self)
        if self.protocol is not None:
            _choice(self.protocol, {"http", "https", "socks4", "socks5"})
        _require(self.attempt_number is None or self.attempt_number >= 1)
        _require(self.http_status is None or 100 <= self.http_status <= 599)
        _utc(self.started_at)
        _duration(self.duration_seconds)
        if self.error_stage is not None:
            _choice(self.error_stage, {"configuration", "dns", "connect", "proxy_auth", "tls",
                                       "write", "read", "timeout", "http", "response", "cancelled", "unknown"})
            _require(self.success is not True)


@dataclass(frozen=True, kw_only=True)
class Observation(Record):
    """Observed egress evidence; never an assertion of full pool membership."""

    record_type: ClassVar[str] = "observation"
    run_id: str
    attempt_id: str
    proxy_id: str
    egress_ip: str
    observed_at: datetime | None = None

    def _validate(self):
        _token(self.run_id)
        _token(self.attempt_id)
        _proxy_id(self.proxy_id)
        try:
            _require("%" not in self.egress_ip)
            object.__setattr__(self, "egress_ip", ipaddress.ip_address(self.egress_ip).compressed)
        except ValueError:
            raise ContractError("Invalid measurement record.") from None
        _utc(self.observed_at)


@dataclass(frozen=True, kw_only=True)
class RunSummary(Record):
    """Logical probes, actual attempts and unique egress counts are distinct."""

    record_type: ClassVar[str] = "run_summary"
    run_id: str
    disposition: str
    logical_probes: int
    actual_attempts: int
    successful_attempts: int
    failed_attempts: int
    unique_egress_ips: int
    unknown_attempts: int = 0
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_seconds: float | None = None
    stop_reason: str | None = None

    def _validate(self):
        _token(self.run_id)
        _choice(self.disposition, {"running", "completed", "interrupted"})
        for value in (self.logical_probes, self.actual_attempts, self.successful_attempts,
                      self.failed_attempts, self.unknown_attempts, self.unique_egress_ips):
            _require(value >= 0)
        _require(self.actual_attempts == self.successful_attempts + self.failed_attempts + self.unknown_attempts)
        _require(self.unique_egress_ips <= self.successful_attempts)
        _utc(self.started_at)
        _utc(self.ended_at)
        # Wall-clock adjustments need not agree with monotonic elapsed time.
        _duration(self.duration_seconds)
        if self.stop_reason is not None:
            _token(self.stop_reason)
