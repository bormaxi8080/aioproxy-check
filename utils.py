"""Async helpers for proxy IP checks."""

import argparse
import asyncio
import hashlib
import ipaddress
import json
import ssl
import sys
from functools import lru_cache
from urllib.parse import urlsplit

import aiohttp
import certifi

from proxy_parser import ProxyParseError, normalize_proxy, parse_proxy

DEFAULT_CHECK_URL = "https://api.myip.com"
DEFAULT_TIMEOUT = 5


class ConfigurationError(ValueError):
    """A fixed, credential-safe input/configuration error."""


class SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's default includes rejected values, which may contain auth.
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid command-line arguments. Use --help for options.\n")


@lru_cache(maxsize=1)
def get_ssl_context():
    """Initialize TLS verification at run time, never at import time."""
    return ssl.create_default_context(cafile=certifi.where())


def public_proxy(proxy: str) -> str:
    """Return a stable public identity, preserving distinct auth assignments."""
    result = parse_proxy(proxy)
    if result.proxy is None:
        return "proxy-invalid"
    parsed = result.proxy
    identity = hashlib.sha256(parsed.url.encode()).hexdigest()[:16]
    host = f"[{parsed.host}]" if ":" in parsed.host else parsed.host
    return f"proxy-{identity} {parsed.scheme}://{host}:{parsed.port}"


def public_url(url: str) -> str:
    """Display only a URL origin; paths, auth, queries and fragments are private."""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        if parsed.scheme not in {"http", "https"} or not host:
            return "[invalid URL]"
        host = f"[{host}]" if ":" in host else host
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{host}{port}"
    except ValueError:
        return "[invalid URL]"


def validate_check_url(url: str):
    try:
        parsed = urlsplit(url)
        port = parsed.port
        host = parsed.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        endpoint = parse_proxy(f"{parsed.scheme}://{host}:{port if port is not None else 443}")
        valid = (parsed.scheme in {"http", "https"} and endpoint.proxy is not None
                 and not any(c.isspace() or ord(c) < 32 for c in url))
    except ValueError:
        valid = False
    if not valid:
        raise ConfigurationError("check-url must be an HTTP(S) URL with a valid host and port.")


def format_error(error: BaseException) -> str:
    """Never expose external exception text, URLs, headers or response bodies."""
    if isinstance(error, ProxyParseError):
        return str(error)
    return type(error).__name__


def run_cli(main):
    """Shared process exit contract for the three legacy entry scripts."""
    try:
        return asyncio.run(main()) or 0
    except (ConfigurationError, ProxyParseError) as error:
        print(f"Configuration error: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        print(f"Run failed: {format_error(error)}", file=sys.stderr)
        return 1


def extract_ip_from_response(response_body: str):
    """Extract IP from JSON/plain-text check service responses."""
    stripped = response_body.strip()
    if not stripped:
        return None

    parsed = stripped
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        parsed = stripped

    candidates = []
    if isinstance(parsed, dict):
        for key in ("ip", "origin", "query"):
            value = parsed.get(key)
            if isinstance(value, str):
                candidates.append(value)
    elif isinstance(parsed, str):
        candidates.append(parsed)

    for candidate in candidates:
        first_part = candidate.split(",")[0].strip()
        try:
            ipaddress.ip_address(first_part)
            return first_part
        except ValueError:
            continue
    return None


async def _get_starship(
    proxy: str,
    check_url: str = DEFAULT_CHECK_URL,
    timeout: int = DEFAULT_TIMEOUT,
):
    """Compatibility alias using the same verified and redacted transport."""
    return await get_starship(proxy, check_url, timeout)


async def get_starship(
    proxy: str,
    check_url: str = DEFAULT_CHECK_URL,
    timeout: int = DEFAULT_TIMEOUT,
):
    """Fetch the caller's IP via the proxy using the shared SSL context."""
    proxy = normalize_proxy(proxy)
    if not proxy:
        raise ConfigurationError("Expected a proxy endpoint.")
    identity = public_proxy(proxy)
    ssl_context = get_ssl_context()
    async with aiohttp.ClientSession() as session:
        try:
            async with session.get(
                    url=check_url,
                    proxy=proxy,
                    ssl=ssl_context,
                    timeout=timeout
            ) as response:
                response.raise_for_status()
                body = await response.text()
                ip = extract_ip_from_response(body)
                if ip is None:
                    return {
                        "status": False,
                        "message": "IP not found in check response",
                        "proxy": identity,
                    }
                return {
                    "status": True,
                    "message": {"ip": ip},
                    "proxy": identity,
                }
        except ValueError:
            raise ConfigurationError("Invalid proxy or target configuration.") from None
        except (aiohttp.ClientError, asyncio.TimeoutError, ssl.SSLError, OSError) as e:
            return {"status": False, "message": format_error(e), "proxy": identity}
