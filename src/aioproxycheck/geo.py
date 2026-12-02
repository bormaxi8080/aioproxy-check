"""Optional post-measurement enrichment; never changes probe outcomes or timing.

Cache schema 1 is independent of measurement schemas. Legacy timestamps stay
unknown and require refresh. One process owns a cache file; atomic replacement
preserves the last valid snapshot if a write or enrichment is interrupted.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time

import aiohttp


DEFAULT_URL = "https://ipwho.is/{ip}"


def _now():
    return datetime.now(timezone.utc)


def _country(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z]{2}", value):
        raise ValueError("Invalid country code.")
    return value.upper()


def _stamp(value):
    if value is None:
        return None
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None or result.utcoffset().total_seconds() != 0:
        raise ValueError("Invalid cache timestamp.")
    return result


@dataclass(frozen=True)
class GeoSettings:
    concurrency: int = 20
    rps: float = 5
    retries: int = 3
    retry_backoff: float = 1
    ttl_seconds: float = 30 * 86400
    negative_ttl_seconds: float = 60
    timeout_seconds: float = 5

    def __post_init__(self):
        if (type(self.concurrency) is not int or self.concurrency < 1
                or type(self.retries) is not int or self.retries < 0):
            raise ValueError("Invalid geo settings.")
        for value in (self.rps, self.retry_backoff, self.ttl_seconds,
                      self.negative_ttl_seconds, self.timeout_seconds):
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError("Invalid geo settings.")
        if self.timeout_seconds == 0:
            raise ValueError("Invalid geo timeout.")


class GeoCache:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else None
        self.entries = {}
        self.negative = {}
        self.issues = []

    @classmethod
    def load(cls, path):
        """Read legacy dictionaries/concatenated JSON and schema-v1 snapshots.

        Invalid/truncated input retains its valid prefix for inspection, but is
        never overwritten implicitly. Unknown legacy ages are not fabricated.
        """
        cache = cls(path)
        try:
            content = cache.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return cache
        except (OSError, UnicodeError):
            cache.issues.append("cache_read_failed")
            return cache
        decoder, offset = json.JSONDecoder(), 0
        while offset < len(content):
            if content[offset].isspace():
                offset += 1
                continue
            try:
                value, offset = decoder.raw_decode(content, offset)
                if not isinstance(value, dict):
                    raise ValueError()
                if "schema_version" in value:
                    if (value.get("schema_version") != 1 or value.get("record_type") != "geo_cache"
                            or not isinstance(value.get("entries"), list)
                            or not isinstance(value.get("negative"), list)):
                        raise ValueError()
                    for entry in value["entries"]:
                        cache._read_entry(entry)
                    for entry in value["negative"]:
                        ip = str(ipaddress.ip_address(entry["ip"]))
                        if _stamp(entry["looked_up_at"]) is None:
                            raise ValueError()
                        cache.negative[ip] = dict(looked_up_at=entry["looked_up_at"])
                elif "ip" in value and "country" in value:
                    if value["country"] != "N/A":
                        cache._read_entry(dict(value, looked_up_at=None))
                else:
                    for ip, country in value.items():
                        # Old checkers sometimes cached N/A; never retain it as
                        # a permanent negative or a successful country result.
                        if country != "N/A":
                            cache._read_entry(dict(ip=ip, country=country, looked_up_at=None))
            except (ValueError, TypeError, KeyError, AttributeError):
                cache.issues.append("invalid_cache_record")
                break
        return cache

    def _read_entry(self, entry):
        ip = str(ipaddress.ip_address(entry["ip"]))
        country = _country(entry["country"])
        stamp = entry["looked_up_at"]
        _stamp(stamp)
        self.entries[ip] = dict(country=country, looked_up_at=stamp)

    def fresh(self, ip, now, settings):
        entry = self.entries.get(ip)
        if entry and self._fresh(entry, now, settings.ttl_seconds):
            return entry["country"]
        negative = self.negative.get(ip)
        if negative and self._fresh(negative, now, settings.negative_ttl_seconds):
            return "N/A"
        return None

    @staticmethod
    def _fresh(entry, now, ttl):
        stamp = _stamp(entry["looked_up_at"])
        return stamp is not None and 0 <= (now - stamp).total_seconds() < ttl

    def save(self):
        """Atomic migration/snapshot. Failed writes leave the old file intact."""
        if self.path is None:
            return
        if self.issues:
            raise OSError("Refusing to replace unreadable cache.")
        payload = dict(schema_version=1, record_type="geo_cache",
                       entries=[dict(ip=ip, **entry) for ip, entry in sorted(self.entries.items())],
                       negative=[dict(ip=ip, **entry) for ip, entry in sorted(self.negative.items())])
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix=".geo-",
                                             dir=self.path.parent, delete=False) as stream:
                temporary = stream.name
                json.dump(payload, stream, sort_keys=True, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            temporary = None
            directory = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if temporary is not None:
                os.unlink(temporary)


class GeoLookupError(Exception):
    def __init__(self, *, retryable=True, retry_after=0):
        super().__init__("Geo lookup failed.")
        self.retryable = retryable
        self.retry_after = retry_after


class GeoEnricher:
    """Shared in-flight lookups and independent geo RPS/concurrency/retries.

    Use as an async context manager. The injected lookup returns a country or
    raises GeoLookupError. Cancellation of one caller does not cancel a shared
    lookup; context exit cancels unfinished work and waits for atomic writes.
    ``enrich`` consumes an iterable with a bounded number of worker tasks.
    """
    def __init__(self, cache=None, settings=None, *, lookup=None, now=_now,
                 monotonic=time.monotonic, sleep=asyncio.sleep):
        self.cache = cache if cache is not None else GeoCache()
        self.settings = settings or GeoSettings()
        self._lookup = lookup
        self.now, self.monotonic, self.sleep = now, monotonic, sleep
        self._pending = {}
        self._semaphore = asyncio.Semaphore(self.settings.concurrency)
        self._rate_lock = asyncio.Lock()
        self._save_lock = asyncio.Lock()
        self._next = 0
        self._session = None
        self._active = False
        self.errors = 0
        self.cache_write_failures = 0

    async def __aenter__(self):
        if self._active:
            raise RuntimeError("Geo enricher already active.")
        if self._lookup is None:
            self._session = aiohttp.ClientSession(
                trust_env=False, timeout=aiohttp.ClientTimeout(total=self.settings.timeout_seconds),
                connector=aiohttp.TCPConnector(limit=self.settings.concurrency))
        self._active = True
        return self

    async def __aexit__(self, *exc):
        self._active = False
        tasks = list(self._pending.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def resolve(self, ip):
        if not self._active:
            raise RuntimeError("Use the geo context manager.")
        ip = str(ipaddress.ip_address(ip))
        if ip in self._pending:
            return await asyncio.shield(self._pending[ip])
        cached = self.cache.fresh(ip, self.now(), self.settings)
        if cached is not None:
            return cached
        task = asyncio.create_task(self._resolve(ip))
        self._pending[ip] = task
        task.add_done_callback(lambda done: self._pending.pop(ip, None))
        return await asyncio.shield(task)

    async def _rate_wait(self):
        async with self._rate_lock:
            delay = max(0, self._next - self.monotonic())
            if delay:
                await self.sleep(delay)
            self._next = self.monotonic() + (1 / self.settings.rps if self.settings.rps else 0)

    async def _http_lookup(self, ip):
        async with self._session.get(DEFAULT_URL.format(ip=ip), ssl=True, allow_redirects=False) as response:
            if response.status != 200:
                try:
                    retry_after = float(response.headers.get("Retry-After", "0"))
                    if not math.isfinite(retry_after):
                        retry_after = 0
                except ValueError:
                    retry_after = 0
                raise GeoLookupError(retryable=response.status == 429 or response.status >= 500,
                                     retry_after=min(max(0, retry_after), 60))
            body = bytearray()
            async for chunk in response.content.iter_chunked(4096):
                body.extend(chunk)
                if len(body) > 65536:
                    raise GeoLookupError(retryable=False)
            data = json.loads(body)
            if not isinstance(data, dict):
                raise GeoLookupError(retryable=False)
            if data.get("success") is False:
                raise GeoLookupError()
            return _country(data.get("country_code"))

    async def _resolve(self, ip):
        async with self._semaphore:
            country = None
            for attempt in range(self.settings.retries + 1):
                try:
                    await self._rate_wait()
                    country = _country(await (self._lookup or self._http_lookup)(ip))
                    break
                except Exception as error:
                    # Never propagate provider payloads/exceptions into proxy
                    # outcomes, cache files or public diagnostics.
                    retryable = not isinstance(error, GeoLookupError) or error.retryable
                    if not retryable or attempt == self.settings.retries:
                        break
                    delay = max(self.settings.retry_backoff * (attempt + 1),
                                error.retry_after if isinstance(error, GeoLookupError) else 0)
                    await self.sleep(delay)
            async with self._save_lock:
                stamp = self.now().isoformat().replace("+00:00", "Z")
                if country is None:
                    self.errors += 1
                    if self.settings.negative_ttl_seconds:
                        self.cache.negative[ip] = dict(looked_up_at=stamp)
                else:
                    self.cache.entries[ip] = dict(country=country, looked_up_at=stamp)
                    self.cache.negative.pop(ip, None)
                # Shield and drain the thread before releasing ownership of the
                # cache, including during cancellation/context teardown.
                write = asyncio.create_task(asyncio.to_thread(self.cache.save))
                try:
                    await asyncio.shield(write)
                except asyncio.CancelledError:
                    await asyncio.gather(write, return_exceptions=True)
                    raise
                except OSError:
                    self.cache_write_failures += 1
            return country or "N/A"

    async def enrich(self, ips):
        iterator = iter(ips)
        results = {}

        async def worker():
            for ip in iterator:
                ip = str(ipaddress.ip_address(ip))
                if ip not in results:
                    results[ip] = await self.resolve(ip)

        async with asyncio.TaskGroup() as group:
            for _ in range(self.settings.concurrency):
                group.create_task(worker())
        return results


def main(argv):
    """Explicit enrichment of a completed/interrupted run; no proxy requests."""
    import argparse
    import sys
    from .history import HistoryError
    from .reports import inventory_report

    class Parser(argparse.ArgumentParser):
        def error(self, message):
            self.exit(2, "Configuration error: invalid enrichment arguments.\n")

    parser = Parser(prog="aioproxy enrich", description="Optional geo requests after measurement, using journal IPs.")
    parser.add_argument("run_directory")
    parser.add_argument("--geo-cache-file", default="geo_ip_cache.json")
    parser.add_argument("--geo-max-concurrency", type=int, default=20)
    parser.add_argument("--geo-rps", type=float, default=5)
    parser.add_argument("--geo-retries", type=int, default=3)
    parser.add_argument("--geo-retry-backoff", type=float, default=1)
    parser.add_argument("--geo-cache-ttl", type=float, default=30 * 86400)
    parser.add_argument("--geo-negative-ttl", type=float, default=60)
    args = parser.parse_args(argv)
    try:
        settings = GeoSettings(concurrency=args.geo_max_concurrency, rps=args.geo_rps,
                               retries=args.geo_retries, retry_backoff=args.geo_retry_backoff,
                               ttl_seconds=args.geo_cache_ttl, negative_ttl_seconds=args.geo_negative_ttl)
        report = inventory_report(args.run_directory)
        cache = GeoCache.load(args.geo_cache_file)

        async def run():
            async with GeoEnricher(cache, settings) as service:
                countries = await service.enrich(
                    ip for family in ("ipv4", "ipv6") for ip in report["observed"][family]["addresses"])
                return dict(schema_version=1, record_type="geo_report", countries=countries,
                            lookup_failures=service.errors, cache_issues=cache.issues,
                            cache_write_failures=service.cache_write_failures,
                            journal_issues=report["journal_issues"], run_id=report["summary"]["run_id"])

        result = asyncio.run(run())
        print(json.dumps(result, sort_keys=True))
        return 0
    except (ValueError, TypeError):
        print("Configuration error: invalid geo settings.", file=sys.stderr)
        return 2
    except HistoryError:
        print("Cannot read run history for enrichment.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Enrichment interrupted; prior cache snapshots are preserved.", file=sys.stderr)
        return 130
