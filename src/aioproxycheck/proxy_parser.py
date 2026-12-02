"""Offline proxy parsing with canonical URLs and credential-safe diagnostics."""

import ipaddress
import json
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote


PROXY_TYPES = ("http", "socks4", "socks5")
PROXY_SCHEMES = ("http", "https", "socks4", "socks5", "socks5h")
HEADER_WORDS = {"host", "port", "login", "user", "username", "pass", "password", "protocol", "type"}
_HOST_TOKEN = r"(?:\[[^\]]+\]|[^:\[\]]+)"


@dataclass(frozen=True)
class ParseDiagnostic:
    """A local parse outcome; never contains the original input or credentials."""

    code: str
    message: str
    line_number: int | None = None


class ProxyParseError(ValueError):
    def __init__(self, diagnostic: ParseDiagnostic):
        self.diagnostic = diagnostic
        location = f"line {diagnostic.line_number}: " if diagnostic.line_number is not None else ""
        super().__init__(f"{location}{diagnostic.code}: {diagnostic.message}")


@dataclass(frozen=True)
class ParsedProxy:
    """Connection URL is private; protocol and target DNS intent are explicit."""

    url: str = field(repr=False)
    scheme: str
    protocol: str
    dns_mode: str
    host: str
    port: int


@dataclass(frozen=True)
class ProxyParseResult:
    line_number: int | None
    status: str
    proxy: ParsedProxy | None = None
    diagnostic: ParseDiagnostic | None = None
    duplicate_of: int | None = None


@dataclass(frozen=True)
class ProxyLoadResult:
    """One entry per input line, retaining order and duplicate pool entries."""

    entries: tuple[ProxyParseResult, ...]

    @property
    def proxies(self) -> list[str]:
        return [entry.proxy.url for entry in self.entries if entry.proxy is not None]

    @property
    def skipped_lines(self) -> int:
        return sum(entry.status == "skipped" for entry in self.entries)

    @property
    def invalid_lines(self) -> int:
        return sum(entry.status == "invalid" for entry in self.entries)

    @property
    def duplicate_count(self) -> int:
        return sum(entry.duplicate_of is not None for entry in self.entries)


def _error(code: str, message: str):
    raise ProxyParseError(ParseDiagnostic(code, message))


def _canonical_host(value: str) -> str:
    bracketed = value.startswith("[") and value.endswith("]")
    host = value[1:-1] if bracketed else value
    if not host or any(c.isspace() or c in "/?#@%[]" for c in host):
        _error("invalid_host", "Expected an IP address or DNS hostname.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if bracketed or ":" in host or re.fullmatch(r"[\d.]+", host):
            _error("invalid_host", "Invalid IP address; IPv6 requires brackets.")
        try:
            hostname = host.encode("idna").decode("ascii").lower()
        except UnicodeError:
            _error("invalid_host", "Invalid DNS hostname.")
        labels = hostname.removesuffix(".").split(".")
        if len(hostname.removesuffix(".")) > 253 or any(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) is None
            for label in labels
        ):
            _error("invalid_host", "Invalid DNS hostname.")
        return hostname
    if address.version == 6 and not bracketed:
        _error("invalid_host", "IPv6 addresses require brackets.")
    if address.version == 4 and bracketed:
        _error("invalid_host", "Brackets are reserved for IPv6 addresses.")
    return address.compressed


def _endpoint(value: str) -> tuple[str, int]:
    match = re.fullmatch(rf"({_HOST_TOKEN}):([^:]*)", value)
    if match is None:
        _error("invalid_format", "Expected host:port; IPv6 addresses require brackets.")
    host = _canonical_host(match[1])
    port = match[2]
    if re.fullmatch(r"[0-9]{1,5}", port) is None or not 1 <= int(port) <= 65535:
        _error("invalid_port", "Port must be an integer from 1 to 65535.")
    return host, int(port)


def _credential(value: str, *, username: bool = False) -> str:
    if re.search(r"%(?![0-9a-fA-F]{2})", value):
        _error("invalid_credentials", "Malformed percent escape; encode literal percent as %25.")
    try:
        decoded = unquote(value, errors="strict")
    except UnicodeError:
        _error("invalid_credentials", "Credentials must use valid UTF-8 escapes.")
    if (username and not decoded) or any(ord(c) < 32 or ord(c) == 127 for c in decoded):
        _error("invalid_credentials", "Username must be nonempty; control characters are forbidden.")
    try:
        return quote(decoded, safe="")
    except UnicodeError:
        _error("invalid_credentials", "Credentials must use valid UTF-8 characters.")


def _credentials(value: str) -> tuple[str, str]:
    if ":" not in value:
        _error("invalid_credentials", "Credentials require username:password.")
    username, password = value.split(":", 1)
    return _credential(username, username=True), _credential(password)


def _has_host_hint(value: str) -> bool:
    """Disambiguate legacy formats without treating credentials as endpoints."""
    host = value.split(":", 1)[0]
    return value.startswith("[") or "." in host or host.lower() == "localhost"


def _parse_authority(value: str) -> tuple[str, int, tuple[str, str] | None]:
    if "@" in value:
        left, right = value.rsplit("@", 1)
        try:
            host, port = _endpoint(right)
        except ProxyParseError as right_error:
            # Retain the documented reverse host:port@user:pass input format.
            # A recognisable right-hand host selects canonical input even when
            # its port is invalid. Never reroute malformed canonical input.
            if _has_host_hint(right) or not _has_host_hint(left):
                raise
            try:
                host, port = _endpoint(left)
            except ProxyParseError:
                raise right_error from None
            credentials = _credentials(right)
        else:
            credentials = _credentials(left)
        return host, port, credentials

    # Legacy colon formats require exactly two credential fields. Use the @
    # format with percent escapes when credentials themselves contain colons.
    first = re.fullmatch(rf"({_HOST_TOKEN}):([^:]*):([^:]*):([^:]*)", value)
    last = re.fullmatch(rf"([^:]*):([^:]*):({_HOST_TOKEN}):([^:]*)", value)
    if first and (
        _has_host_hint(first[1]) or last is None or not _has_host_hint(last[3])
    ):
        host, port = _endpoint(f"{first[1]}:{first[2]}")
        return host, port, _credentials(f"{first[3]}:{first[4]}")
    if last:
        host, port = _endpoint(f"{last[3]}:{last[4]}")
        return host, port, _credentials(f"{last[1]}:{last[2]}")
    host, port = _endpoint(value)
    return host, port, None


def _skip_code(value: str) -> str | None:
    if not value:
        return "empty"
    if value.startswith("#"):
        return "comment"
    # Only a row of known column names is a header, never a substring match in
    # a proxy hostname or credential. Quoted CSV/whitespace headers are accepted.
    if re.fullmatch(r"[a-zA-Z,;:\s|\"']+", value):
        words = re.findall(r"[a-z]+", value.lower())
        if {"host", "port"} <= set(words) and set(words) <= HEADER_WORDS:
            return "header"
    return None


def parse_proxy(proxy: str, proxy_type: str = "http", *, line_number: int | None = None) -> ProxyParseResult:
    """Parse locally without network access; diagnostics never echo input.

    ``socks5`` means local target DNS and ``socks5h`` means remote target DNS.
    HTTP(S) target DNS is performed by the proxy. Transport execution must honor
    these policies separately; parsing does not establish connectivity.
    """
    stripped = proxy.strip()
    skip = _skip_code(stripped)
    if skip:
        return ProxyParseResult(line_number, "skipped", diagnostic=ParseDiagnostic(skip, "Non-proxy input line.", line_number))
    try:
        if any(ord(c) < 32 or ord(c) == 127 for c in stripped):
            _error("invalid_format", "Control characters are forbidden in proxy input.")
        scheme = proxy_type.lower()
        value = stripped
        if "://" in stripped:
            scheme, value = stripped.split("://", 1)
            scheme = scheme.lower()
        if scheme not in PROXY_SCHEMES:
            _error("unsupported_scheme", "Supported schemes: http, https, socks4, socks5, socks5h.")
        host, port, credentials = _parse_authority(value)
        authority_host = f"[{host}]" if ":" in host else host
        auth = f"{credentials[0]}:{credentials[1]}@" if credentials is not None else ""
        url = f"{scheme}://{auth}{authority_host}:{port}"
        protocol = "socks5" if scheme == "socks5h" else scheme
        dns_mode = "remote" if scheme == "socks5h" else "local" if scheme.startswith("socks") else "proxy"
        return ProxyParseResult(line_number, "valid", ParsedProxy(url, scheme, protocol, dns_mode, host, port))
    except ProxyParseError as exc:
        diagnostic = ParseDiagnostic(exc.diagnostic.code, exc.diagnostic.message, line_number)
        return ProxyParseResult(line_number, "invalid", diagnostic=diagnostic)


def normalize_proxy(proxy: str, proxy_type: str = "http") -> str:
    """Return a canonical URL, empty for ignored input, or raise ProxyParseError.

    Unlike the old permissive parser, invalid input is never returned as a URL.
    Existing percent escapes are decoded once and encoded canonically.
    """
    result = parse_proxy(proxy, proxy_type)
    if result.status == "invalid":
        raise ProxyParseError(result.diagnostic)
    return result.proxy.url if result.proxy else ""


def load_proxy_file_detailed(proxy_file: Path, proxy_type: str = "http") -> ProxyLoadResult:
    """Read every line, reporting invalid input and canonical duplicate origins."""
    entries = []
    first_lines = {}
    with open(proxy_file, "r", encoding="utf-8") as file_obj:
        for number, line in enumerate(file_obj, 1):
            result = parse_proxy(line, proxy_type, line_number=number)
            if result.proxy is not None:
                first = first_lines.setdefault(result.proxy.url, number)
                if first != number:
                    result = ProxyParseResult(number, "valid", result.proxy, duplicate_of=first)
            entries.append(result)
    return ProxyLoadResult(tuple(entries))


def load_proxy_file(proxy_file: Path, proxy_type: str = "http"):
    """Compatibility (URLs, skipped count) interface; invalid input raises."""
    result = load_proxy_file_detailed(proxy_file, proxy_type)
    for entry in result.entries:
        if entry.status == "invalid":
            raise ProxyParseError(entry.diagnostic)
    return result.proxies, result.skipped_lines


def load_domains(domains_file: Path):
    """Load domain names from domains.json-like files."""
    with open(domains_file, "r", encoding="utf-8") as file_obj:
        data = json.load(file_obj)

    domains = []
    if isinstance(data, list):
        for item in data:
            if isinstance(item, str):
                domain = item
            elif isinstance(item, dict):
                domain = item.get("domain") or item.get("host") or item.get("url")
            else:
                continue
            if isinstance(domain, str) and domain.strip():
                domains.append(domain.strip())
    elif isinstance(data, dict):
        for value in data.values():
            if isinstance(value, str) and value.strip():
                domains.append(value.strip())
            elif isinstance(value, dict):
                domain = value.get("domain") or value.get("host") or value.get("url")
                if isinstance(domain, str) and domain.strip():
                    domains.append(domain.strip())

    # Local import avoids a parser/transport import cycle.
    from .domains import normalize_target
    return [normalize_target(domain) for domain in domains]


def select_domains(domains, domain_checks: str):
    """Return all domains or a random sample based on a CLI value."""
    if domain_checks == "all":
        return list(domains)

    count = int(domain_checks)
    if count < 1:
        raise ValueError("domain check count must be >= 1")
    if count >= len(domains):
        return list(domains)
    return random.sample(list(domains), count)
