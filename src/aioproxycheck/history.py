"""Schema-v1 append-only history; no I/O occurs until explicitly requested.

A newline-terminated envelope commits one attempt and its observation together.
Only the writer owns the journal; append returns after flush + fsync. Reports
are disposable. Terminal journal evidence, rather than a cached report or a
stale manifest, establishes completion. No resume or tail repair is implicit.
"""

import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from importlib.metadata import version
import json
import os
from pathlib import Path
import sqlite3
import time
from typing import ClassVar
from uuid import uuid4

import aiohttp

from .contracts import (Attempt, Observation, Record, RunConfig, RunSummary,
                        _choice, _endpoint, _require, _token, _utc, _duration)
from .sources import PoolSnapshot, _digest, _fingerprint
from .transport import AttemptResult, Endpoint, TransportSettings
from .runner import DiscoverySettings

MAX_JOURNAL_LINE_BYTES = 65536


class HistoryError(ValueError):
    """Safe persistence/recovery failure; never includes external text or paths."""


@dataclass(frozen=True, kw_only=True)
class PublicEndpoint(Record):
    record_type: ClassVar[str] = "history_endpoint"
    origin: str
    endpoint_id: str

    def _validate(self):
        _endpoint(self.origin)
        _token(self.endpoint_id)


@dataclass(frozen=True, kw_only=True)
class HistoryPolicy(Record):
    record_type: ClassVar[str] = "history_policy"
    endpoints: tuple[PublicEndpoint, ...]
    endpoint_strategy: str
    connect_timeout: float
    read_timeout: float
    total_timeout: float
    max_response_bytes: int
    connection_policy: str
    ip_family: str
    retries: int
    retry_backoff: float
    aiohttp_socks_version: str
    python_socks_version: str
    tls_verification: bool = True
    trust_env: bool = False
    redirects: bool = False
    implicit_retries: bool = False
    http_version: str = "1.1"

    def _validate(self):
        _require(bool(self.endpoints))
        _choice(self.endpoint_strategy, {"alternate", "verify"})
        TransportSettings(**{k: getattr(self, k) for k in (
            "connect_timeout", "read_timeout", "total_timeout", "max_response_bytes",
            "connection_policy", "ip_family", "retries", "retry_backoff")})
        _require(self.tls_verification and not self.trust_env and not self.redirects
                 and not self.implicit_retries and self.http_version == "1.1")
        _token(self.aiohttp_socks_version)
        _token(self.python_socks_version)


@dataclass(frozen=True, kw_only=True)
class RunManifest(Record):
    record_type: ClassVar[str] = "run_manifest"
    run_id: str
    config: RunConfig
    pool: PoolSnapshot
    policy: HistoryPolicy
    software_version: str
    input_fingerprint: str
    settings_fingerprint: str
    started_at: datetime
    disposition: str = "running"
    discovery: DiscoverySettings | None = None

    def _validate(self):
        _token(self.software_version)
        _utc(self.started_at)
        _choice(self.disposition, {"running", "completed", "interrupted"})
        _require(self.run_id == self.config.run_id and self.config.pool_id == self.pool.pool_id
                 and self.config.proxy_ids == tuple(p.proxy_id for p in self.pool.proxies)
                 and self.config.endpoints == tuple(e.origin for e in self.policy.endpoints))
        _require(self.config.engine == "aiohttp" and self.config.engine_version is not None
                 and self.config.ip_family == self.policy.ip_family
                 and self.config.connection_policy == self.policy.connection_policy
                 and self.config.retries == self.policy.retries
                 and self.config.timeout_seconds == self.policy.total_timeout)
        modes = {p.dns_mode for p in self.pool.proxies}
        _require(self.config.dns_mode == (next(iter(modes)) if len(modes) == 1 else None))
        if self.discovery is not None:
            _require(self.config.concurrency == self.discovery.concurrency
                     and self.config.max_requests == self.discovery.max_requests)
        for value in (self.input_fingerprint, self.settings_fingerprint):
            _digest(value)
        _require(self.input_fingerprint == _input_fingerprint(self.pool)
                 and self.settings_fingerprint == _settings_fingerprint(self.config, self.policy, self.discovery))


def _input_fingerprint(pool):
    return _fingerprint([[s.source_id, s.locator_fingerprint, s.raw_fingerprint] for s in pool.sources])


def _settings_fingerprint(config, policy, discovery=None):
    parts = [{
        k: v for k, v in config.to_dict().items() if k not in {"run_id", "pool_id", "proxy_ids"}
    }, policy.to_dict()]
    # Existing schema-v1 history keeps its original fingerprint. The optional
    # tagged discovery contract adds settings without redefining old records.
    if discovery is not None:
        parts.append(discovery.to_dict())
    return _fingerprint(parts)


@dataclass(frozen=True, kw_only=True)
class JournalAttempt(Record):
    record_type: ClassVar[str] = "journal_attempt"
    sequence: int
    attempt: Attempt
    observation: Observation | None
    retryable: bool
    retry_number: int

    def _validate(self):
        _require(self.sequence > 0 and self.retry_number >= 0)
        _require((self.attempt.success is True) == (self.observation is not None))
        if self.observation is not None:
            _require((self.observation.run_id, self.observation.attempt_id, self.observation.proxy_id)
                     == (self.attempt.run_id, self.attempt.attempt_id, self.attempt.proxy_id))


@dataclass(frozen=True, kw_only=True)
class JournalEnd(Record):
    record_type: ClassVar[str] = "journal_end"
    sequence: int
    run_id: str
    disposition: str
    ended_at: datetime
    duration_seconds: float
    stop_reason: str

    def _validate(self):
        _require(self.sequence > 0)
        _token(self.run_id)
        _choice(self.disposition, {"completed", "interrupted"})
        _utc(self.ended_at)
        _duration(self.duration_seconds)
        _token(self.stop_reason)


@dataclass(frozen=True)
class RebuiltHistory:
    summary: RunSummary
    issues: tuple[str, ...]
    valid_records: int


class _Replay:
    """Disk-backed identity sets bound memory independently of attempt count."""

    def __init__(self, manifest):
        self.manifest = manifest
        self.proxies = {p.proxy_id: p for p in manifest.pool.proxies}
        self.endpoints = {(e.origin, e.endpoint_id) for e in manifest.policy.endpoints}
        self.db = sqlite3.connect("")  # Private temporary database, removed on close.
        self.db.executescript("""
            CREATE TABLE attempts (id TEXT PRIMARY KEY);
            CREATE TABLE probes (id TEXT PRIMARY KEY, proxy_id TEXT);
            CREATE TABLE ips (ip TEXT PRIMARY KEY);
        """)
        self.count = self.success = self.failed = self.unknown = 0
        self.end = None

    def add(self, record):
        _require(self.end is None and record.sequence == self.count + 1)
        config = self.manifest.config
        if isinstance(record, JournalEnd):
            _require(record.run_id == config.run_id)
            _require(record.disposition != "completed" or self.unknown == 0)
            self.end = record
        else:
            a = record.attempt
            _require(a.run_id == config.run_id and a.proxy_id in self.proxies
                     and (a.endpoint, a.endpoint_id) in self.endpoints)
            proxy = self.proxies[a.proxy_id]
            _require((a.engine, a.engine_version, a.ip_family, a.connection_policy, a.protocol, a.dns_mode)
                     == (config.engine, config.engine_version, config.ip_family,
                         config.connection_policy, proxy.protocol, proxy.dns_mode))
            _require(record.retry_number <= self.manifest.policy.retries)
            try:
                self.db.execute("INSERT INTO attempts VALUES (?)", (a.attempt_id,))
            except sqlite3.IntegrityError:
                raise HistoryError("Duplicate journal attempt.") from None
            existing = self.db.execute("SELECT proxy_id FROM probes WHERE id = ?", (a.probe_id,)).fetchone()
            _require(existing is None or existing[0] == a.proxy_id)
            self.db.execute("INSERT OR IGNORE INTO probes VALUES (?, ?)", (a.probe_id, a.proxy_id))
            if record.observation:
                self.db.execute("INSERT OR IGNORE INTO ips VALUES (?)", (record.observation.egress_ip,))
            self.success += a.success is True
            self.failed += a.success is False
            self.unknown += a.success is None
        self.count += 1

    def summary(self, issues):
        end = self.end
        disposition = end.disposition if end and not issues else "interrupted"
        return RunSummary(
            run_id=self.manifest.run_id, disposition=disposition,
            logical_probes=self.db.execute("SELECT COUNT(*) FROM probes").fetchone()[0],
            actual_attempts=self.success + self.failed + self.unknown,
            successful_attempts=self.success, failed_attempts=self.failed,
            unknown_attempts=self.unknown,
            unique_egress_ips=self.db.execute("SELECT COUNT(*) FROM ips").fetchone()[0],
            started_at=self.manifest.started_at, ended_at=end.ended_at if end else None,
            duration_seconds=end.duration_seconds if end else None,
            stop_reason=issues[0] if issues else end.stop_reason)

    def close(self):
        self.db.close()


def rebuild_summary(run_directory) -> RebuiltHistory:
    """Read-only prefix recovery. Corruption is reported, never repaired/skipped.

    Even a syntactically valid final JSON object without a newline is truncated.
    A hard crash with no terminal record has an unknown end time and duration.
    Cached summary.json is deliberately never read.
    """
    replay = None
    try:
        directory = Path(run_directory)
        manifest = RunManifest.from_json((directory / "manifest.json").read_text(encoding="utf-8"))
        replay = _Replay(manifest)
        issues = []
        with (directory / "observations.jsonl").open("rb") as journal:
            while line := journal.readline(MAX_JOURNAL_LINE_BYTES + 1):
                if len(line) > MAX_JOURNAL_LINE_BYTES:
                    issues.append("journal_record_too_large")
                    break
                if not line.endswith(b"\n"):
                    issues.append("truncated_tail")
                    break
                try:
                    data = json.loads(line)
                    cls = {"journal_attempt": JournalAttempt, "journal_end": JournalEnd}.get(data.get("record_type"))
                    _require(cls is not None)
                    replay.add(cls.from_dict(data))
                except (ValueError, TypeError, AttributeError, UnicodeError):
                    issues.append("invalid_journal_record")
                    break
        if replay.end is None and not issues:
            issues.append("missing_terminal_record")
        if replay.end and replay.end.disposition == "completed" and manifest.disposition == "interrupted":
            issues.append("completion_not_confirmed")
        return RebuiltHistory(replay.summary(issues), tuple(issues), replay.count)
    except (OSError, ValueError, TypeError, sqlite3.Error, UnicodeError):
        raise HistoryError("Cannot rebuild run history.") from None
    finally:
        if replay is not None:
            replay.close()


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_record(path, record):
    temporary = path.with_name("." + path.name + "-" + uuid4().hex)
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            stream.write(record.to_json() + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _append_record(stream, record):
    line = (record.to_json() + "\n").encode()
    if len(line) > MAX_JOURNAL_LINE_BYTES:
        raise HistoryError("Journal record too large.")
    stream.write(line)
    stream.flush()
    os.fsync(stream.fileno())


async def _settle(task):
    """Finish an owned write/close before propagating caller cancellation."""
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError()
    return result


class RunHistory:
    """One async owner per exclusive run directory; append is a durable barrier.

    The queue holds at most queue_size results plus one active disk write.
    Producers must await append before advancing their transport iterator.
    Cancellation of append drains its accepted result before propagating.
    Context exit drains all accepted results and writes a terminal disposition.
    A writer failure stops acceptance, fails waiters and can never mark complete.
    """

    @classmethod
    async def create(cls, root, config: RunConfig, pool: PoolSnapshot, *,
                     settings: TransportSettings, endpoints: tuple[Endpoint, ...],
                     endpoint_strategy="alternate", queue_size=64, discovery=None):
        try:
            _require(type(config) is RunConfig and type(pool) is PoolSnapshot
                     and type(settings) is TransportSettings and type(queue_size) is int and queue_size > 0)
            _require(type(endpoints) is tuple and bool(endpoints)
                     and all(type(e) is Endpoint for e in endpoints))
            policy = HistoryPolicy(
                endpoints=tuple(PublicEndpoint(origin=e.origin, endpoint_id=e.endpoint_id) for e in endpoints),
                endpoint_strategy=endpoint_strategy,
                **{k: getattr(settings, k) for k in (
                    "connect_timeout", "read_timeout", "total_timeout", "max_response_bytes",
                    "connection_policy", "ip_family", "retries", "retry_backoff")},
                aiohttp_socks_version=version("aiohttp-socks"), python_socks_version=version("python-socks"))
            modes = {p.dns_mode for p in pool.proxies}
            normalized = replace(config, pool_id=pool.pool_id,
                                 endpoints=tuple(e.origin for e in endpoints),
                                 engine="aiohttp", engine_version=aiohttp.__version__,
                                 dns_mode=next(iter(modes)) if len(modes) == 1 else None,
                                 ip_family=settings.ip_family, connection_policy=settings.connection_policy,
                                 retries=settings.retries, timeout_seconds=settings.total_timeout)
            manifest = RunManifest(
                run_id=config.run_id, config=normalized, pool=pool, policy=policy,
                software_version=version("aioproxy-check"), started_at=datetime.now(timezone.utc),
                input_fingerprint=_input_fingerprint(pool),
                discovery=discovery,
                settings_fingerprint=_settings_fingerprint(normalized, policy, discovery))
            # No user-controlled path escapes; a collision is an error, never reuse.
            _require(config.run_id not in {".", ".."})
        except (ValueError, TypeError, AttributeError):
            raise HistoryError("Invalid history configuration.") from None
        # Creation has no network operations. No awaits between mkdir and owning
        # the handle/task, so cancellation cannot strand a half-owned writer.
        directory = Path(root) / config.run_id
        stream = replay = None
        try:
            directory.parent.mkdir(parents=True, exist_ok=True)
            directory.mkdir(mode=0o700)
            _atomic_record(directory / "manifest.json", manifest)
            stream = (directory / "observations.jsonl").open("xb")
            stream.flush()
            os.fsync(stream.fileno())
            with (directory / "run.log").open("x", encoding="utf-8") as log:
                log.write("Run history created.\n")
                log.flush()
                os.fsync(log.fileno())
            _sync_directory(directory)
            _sync_directory(directory.parent)
            replay = _Replay(manifest)
            self = cls()
            self.directory, self.manifest = directory, manifest
            self._stream, self._replay = stream, replay
            self._started = time.monotonic()
            self._queue = asyncio.Queue(maxsize=queue_size)
            self._pending = set()
            self._closing = self._failed = False
            self._close_task = None
            self._writer = asyncio.create_task(self._write_loop())
            return self
        except (OSError, ValueError, sqlite3.Error):
            if stream is not None:
                stream.close()
            if replay is not None:
                replay.close()
            raise HistoryError("Cannot create exclusive run history.") from None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        await self.close(disposition="interrupted" if exc_type else "completed",
                         stop_reason="cancelled" if exc_type and issubclass(exc_type, asyncio.CancelledError)
                         else "execution_failure" if exc_type else "finished")

    async def append(self, result: AttemptResult):
        if self._closing or self._failed:
            raise HistoryError("Run history is not accepting attempts.")
        try:
            _require(type(result) is AttemptResult)
            # Validate at entry and again in the single writer for sequence,
            # duplicate and manifest compatibility checks.
            JournalAttempt(sequence=1, attempt=result.attempt, observation=result.observation,
                           retryable=result.retryable, retry_number=result.retry_number)
        except (ValueError, TypeError, AttributeError):
            raise HistoryError("Invalid journal attempt.") from None
        task = asyncio.create_task(self._submit(result))
        self._pending.add(task)
        try:
            await _settle(task)
        finally:
            self._pending.discard(task)

    async def _submit(self, result):
        future = asyncio.get_running_loop().create_future()
        await self._queue.put((result, future))
        await future

    async def _write_loop(self):
        while True:
            item = await self._queue.get()
            if item is None:
                self._queue.task_done()
                return
            result, future = item
            try:
                if self._failed:
                    raise HistoryError("Run journal writer failed.")
                if isinstance(result, AttemptResult):
                    record = JournalAttempt(sequence=self._replay.count + 1,
                                            attempt=result.attempt, observation=result.observation,
                                            retryable=result.retryable, retry_number=result.retry_number)
                else:
                    record = replace(result, sequence=self._replay.count + 1)
                self._replay.add(record)
                await asyncio.to_thread(_append_record, self._stream, record)
                future.set_result(None)
            except Exception:
                self._failed = True
                future.set_exception(HistoryError("Run journal writer failed."))
            finally:
                self._queue.task_done()

    async def close(self, *, disposition="completed", stop_reason="finished"):
        try:
            _choice(disposition, {"completed", "interrupted"})
            _token(stop_reason)
        except (ValueError, TypeError):
            raise HistoryError("Invalid run disposition.") from None
        if self._close_task is None:
            self._closing = True
            self._close_task = asyncio.create_task(self._finish(disposition, stop_reason))
        return await _settle(self._close_task)

    async def _finish(self, disposition, stop_reason):
        try:
            if self._pending:
                await asyncio.gather(*tuple(self._pending), return_exceptions=True)
            if not self._failed:
                # An unknown in-flight outcome cannot establish completion.
                if self._replay.unknown and disposition == "completed":
                    disposition, stop_reason = "interrupted", "unknown_attempts"
                end = JournalEnd(sequence=1, run_id=self.manifest.run_id,
                                 disposition=disposition, stop_reason=stop_reason,
                                 ended_at=datetime.now(timezone.utc),
                                 duration_seconds=time.monotonic() - self._started)
                await self._submit(end)
        except Exception:
            self._failed = True
        finally:
            await self._queue.put(None)
            await self._writer
            try:
                self._stream.close()
            except OSError:
                self._failed = True
            finally:
                self._replay.close()
        try:
            if self._failed:
                # A failed fsync can leave a syntactically complete terminal
                # line. Preserve the known failure before deriving reports.
                self.manifest = replace(self.manifest, disposition="interrupted")
                await asyncio.to_thread(_atomic_record, self.directory / "manifest.json", self.manifest)
            rebuilt = await asyncio.to_thread(rebuild_summary, self.directory)
            self.manifest = replace(self.manifest, disposition=rebuilt.summary.disposition)
            await asyncio.to_thread(_atomic_record, self.directory / "manifest.json", self.manifest)
            await asyncio.to_thread(_atomic_record, self.directory / "summary.json", rebuilt.summary)
        except Exception:
            raise HistoryError("Cannot finalize run history.") from None
        if self._failed:
            raise HistoryError("Run journal writer failed; history is interrupted.")
        return rebuilt
