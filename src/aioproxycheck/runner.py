"""Bounded discovery with explicit sampling semantics and injectable time.

Sweep cadence is start-to-start; missed ticks are skipped rather than replayed
in a burst. A deadline prevents new requests, while admitted requests retain
their configured transport timeouts. Observations never prove completeness.
"""

import asyncio
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import math
import time
from typing import ClassVar
from uuid import uuid4

from .contracts import Record, Probe, _require, _token
from .transport import Transport, TransportCancelledError


@dataclass(frozen=True, kw_only=True)
class DiscoverySettings(Record):
    record_type: ClassVar[str] = "discovery_settings"
    profile: str = "repeat"
    rounds: int | None = 1
    duration_seconds: float | None = None
    interval_seconds: float = 1
    full_sweep_interval_seconds: float = 60
    concurrency: int = 10
    rps: float = 10
    max_requests: int = 1000
    sentinel_count: int = 0
    pilot_rounds: int = 0
    rotation_behavior: str = "unknown"
    expected_rotation_seconds: float | None = None
    session_label: str | None = None
    no_growth_sweeps: int | None = None
    min_duration_seconds: float = 0
    min_full_windows: int = 2

    def _validate(self):
        _require(self.profile in {"repeat", "timed"})
        _require(self.rounds is None or self.rounds > 0)
        _require(self.profile != "repeat" or self.rounds is not None)
        _require(self.profile != "timed" or (self.duration_seconds is not None and self.rounds is None))
        for value in (self.interval_seconds, self.full_sweep_interval_seconds, self.rps):
            _require(value > 0)
        for value in (self.duration_seconds, self.expected_rotation_seconds):
            _require(value is None or value > 0)
        _require(self.concurrency > 0 and self.max_requests > 0
                 and self.sentinel_count >= 0 and self.pilot_rounds >= 0
                 and self.min_duration_seconds >= 0 and self.min_full_windows >= 2)
        _require(self.rotation_behavior in {"unknown", "time", "connection", "session"})
        if self.session_label is not None:
            _token(self.session_label)
        _require(self.rotation_behavior != "session" or self.session_label is not None)
        _require(self.no_growth_sweeps is None or (self.no_growth_sweeps > 0 and self.min_duration_seconds > 0))


class SystemClock:
    def monotonic(self):
        return time.monotonic()

    async def sleep(self, seconds):
        await asyncio.sleep(seconds)


def preview(pool, schedule, settings, endpoints, strategy="alternate"):
    """Pure plan: no source reads, sessions, pilot requests or output files."""
    _require(type(schedule) is DiscoverySettings and bool(pool.routing_urls)
             and bool(endpoints) and strategy in {"alternate", "verify"})
    count = len(pool.routing_urls)
    _require(schedule.sentinel_count <= count)
    return dict(schedule=schedule.to_dict(), proxy_entries=count,
                distinct_proxy_ids=len({p.proxy_id for p in pool.snapshot.proxies}),
                sentinel_proxy_ids=[p.proxy_id for p in pool.snapshot.proxies[:schedule.sentinel_count]],
                endpoints=[dict(origin=e.origin, endpoint_id=e.endpoint_id) for e in endpoints],
                endpoint_strategy=strategy, connection_policy=settings.connection_policy,
                transport_settings=asdict(settings),
                worst_case_requests_per_probe=len(endpoints) * (settings.retries + 1),
                request_budget_includes="pilots,endpoints,retries",
                window_seconds=schedule.expected_rotation_seconds or (
                    schedule.full_sweep_interval_seconds if schedule.profile == "timed" else schedule.interval_seconds),
                deadline_policy="stop_admission_then_drain",
                completeness="observed_sample_only", independent_assignments=None)


class _Admission:
    def __init__(self, schedule, clock, resume=None):
        self.schedule, self.clock = schedule, clock
        self.started = clock.monotonic()
        elapsed = (datetime.now(timezone.utc) - resume.origin_started_at).total_seconds() if resume else 0
        _require(elapsed >= 0)
        self.deadline = (self.started + max(0, schedule.duration_seconds - elapsed)
                         if schedule.duration_seconds is not None else math.inf)
        self.next_request = self.started
        self.count = resume.spent_requests if resume else 0
        self.reason = None
        self.lock = asyncio.Lock()

    def stopped(self):
        if self.count >= self.schedule.max_requests:
            self.reason = "max_requests"
        elif self.clock.monotonic() >= self.deadline:
            self.reason = "duration"
        return self.reason is not None

    async def acquire(self):
        async with self.lock:
            if self.stopped():
                return False
            now = self.clock.monotonic()
            due = max(now, self.next_request)
            if due >= self.deadline:
                await self.clock.sleep(max(0, self.deadline - now))
                self.reason = "duration"
                return False
            if due > now:
                await self.clock.sleep(due - now)
            if self.stopped():
                return False
            self.count += 1
            self.next_request = self.clock.monotonic() + 1 / self.schedule.rps
            return True


async def discover(pool, schedule, settings, endpoints, history, *, strategy="alternate",
                   clock=None, transport_factory=Transport):
    """One run owner. Every result reaches the durable sink before more work.

At most concurrency iterators are advanced together. Each selected pool entry
gets one turn before any retry/secondary endpoint gets its next turn. Sentinels
use the first configured entries; full sweeps always include the entire pool.
Duplicate inputs remain distinct scheduling entries, with shared public IDs.
"""
    plan = preview(pool, schedule, settings, endpoints, strategy)
    clock = clock or SystemClock()
    resume = getattr(history.manifest, "resume", None)
    admission = _Admission(schedule, clock, resume)
    counts = [0] * len(pool.routing_urls)
    seen = set()
    full_windows = set()
    full_sweeps = successful_full_sweeps = quiet = rounds = pilot_sweeps = sentinel_sweeps = 0
    if resume:
        rounds, pilot_sweeps = resume.completed_rounds, resume.completed_pilots
    next_full = next_tick = admission.started
    last_full_size = 0
    transports = {}

    async with AsyncExitStack() as stack:
        async def sweep(indices, kind):
            iterators = []
            observed = set()
            started = clock.monotonic()
            for index in indices:
                if admission.stopped():
                    break
                if index not in transports:
                    transports[index] = await stack.enter_async_context(
                        transport_factory(pool.routing_urls[index], settings))
                transport = transports[index]
                probe = Probe(run_id=history.manifest.run_id,
                              probe_id=kind + "-" + uuid4().hex,
                              proxy_id=transport.proxy.proxy_id, endpoint=endpoints[0].origin,
                              endpoint_id=endpoints[0].endpoint_id,
                              scheduled_at=datetime.now(timezone.utc))
                iterator = transport.probe(probe, endpoints, strategy=strategy,
                                           before_attempt=admission.acquire,
                                           on_start=getattr(history, "start_attempt", None))
                iterators.append((index, iterator))

            async def advance(index, iterator):
                try:
                    result = await anext(iterator)
                except StopAsyncIteration:
                    return False
                except TransportCancelledError as error:
                    await history.append(error.result)
                    raise
                await history.append(result)
                counts[index] += 1
                if result.observation is not None:
                    seen.add((index, result.observation.egress_ip))
                    observed.add(index)
                return True

            pending = iterators
            try:
                while pending and not admission.stopped():
                    following = []
                    for offset in range(0, len(pending), schedule.concurrency):
                        batch = pending[offset:offset + schedule.concurrency]
                        # TaskGroup drains/cancels siblings on failure before
                        # sessions close or the caller finalizes its history.
                        async with asyncio.TaskGroup() as group:
                            tasks = [group.create_task(advance(*pair)) for pair in batch]
                        following.extend(pair for pair, task in zip(batch, tasks) if task.result())
                        if admission.stopped():
                            break
                    pending = following
            finally:
                for _, iterator in iterators:
                    await iterator.aclose()
            # Failures/partial sweeps cannot establish a quiet observation window.
            complete = len(observed) == len(indices)
            if hasattr(history, "finish_sweep") and not admission.stopped():
                await history.finish_sweep(kind)
            return complete, started

        for _ in range(pilot_sweeps, schedule.pilot_rounds):
            if admission.stopped():
                break
            await sweep(range(len(counts)), "pilot")
            pilot_sweeps += 1

        while not admission.stopped():
            now = clock.monotonic()
            if schedule.profile == "repeat":
                if rounds >= schedule.rounds:
                    admission.reason = "rounds"
                    break
                full = True
            else:
                full = now >= next_full
            indices = range(len(counts)) if full else range(schedule.sentinel_count)
            if indices:
                complete, started = await sweep(indices, "full" if full else "sentinel")
                if full:
                    full_sweeps += 1
                    rounds += 1
                    if complete:
                        successful_full_sweeps += 1
                        full_windows.add(int((started - admission.started) / plan["window_seconds"]))
                    growth = len(seen) > last_full_size
                    quiet = quiet + 1 if complete and not growth else 0
                    last_full_size = len(seen)
                    elapsed = clock.monotonic() - admission.started
                    if (schedule.no_growth_sweeps is not None and quiet >= schedule.no_growth_sweeps
                            and elapsed >= schedule.min_duration_seconds
                            and elapsed >= schedule.min_full_windows * plan["window_seconds"]
                            and len(full_windows) >= schedule.min_full_windows
                            and not admission.stopped()):
                        admission.reason = "no_growth"
                        break
                else:
                    sentinel_sweeps += 1
            if schedule.profile == "repeat" and rounds >= schedule.rounds:
                if not admission.stopped():
                    admission.reason = "rounds"
                break
            now = clock.monotonic()
            if schedule.profile == "timed":
                if full:
                    # Preserve start-to-start full cadence and skip missed ticks.
                    next_full = started + schedule.full_sweep_interval_seconds
                    if next_full <= now:
                        next_full += (int((now - next_full) / schedule.full_sweep_interval_seconds) + 1) * schedule.full_sweep_interval_seconds
                if next_tick <= now:
                    next_tick += (int((now - next_tick) / schedule.interval_seconds) + 1) * schedule.interval_seconds
                due = min(next_tick, next_full) if schedule.sentinel_count else next_full
            else:
                due = started + schedule.interval_seconds
            await clock.sleep(max(0, min(due, admission.deadline) - now))

    return dict(stop_reason=admission.reason, actual_attempts=admission.count,
                prior_attempts=resume.spent_requests if resume else 0,
                full_sweeps_started=full_sweeps, successful_full_sweeps=successful_full_sweeps,
                full_observation_windows=len(full_windows),
                elapsed_observation_windows=int((clock.monotonic() - admission.started) / plan["window_seconds"]),
                pilot_sweeps=pilot_sweeps, sentinel_sweeps=sentinel_sweeps,
                per_entry_attempts=counts, unique_egress_ips=len({ip for _, ip in seen}),
                elapsed_seconds=clock.monotonic() - admission.started,
                independent_assignments=None, completeness="observed_sample_only")
