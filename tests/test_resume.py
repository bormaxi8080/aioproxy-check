"""Offline interruption, conservative crash accounting and continuation contracts."""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import aioproxycheck.history as history_module
from aioproxycheck.contracts import RunConfig
from aioproxycheck.history import HistoryError, RunHistory, RunManifest, inspect_resume, rebuild_summary
from aioproxycheck.runner import DiscoverySettings, discover
from aioproxycheck.transport import Endpoint
import test_runner
from test_runner import pool, Clock
from test_transport import FakeProxy


class ResumeTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_runner.RunnerTests.asyncSetUp

    def config(self, loaded, schedule, name):
        return RunConfig(run_id=name, proxy_ids=tuple(p.proxy_id for p in loaded.snapshot.proxies),
                         endpoints=tuple(e.origin for e in self.endpoints),
                         concurrency=schedule.concurrency, max_requests=schedule.max_requests)

    async def interrupted(self, root, schedule, name="parent"):
        loaded = await pool()
        history = await RunHistory.create(root, self.config(loaded, schedule, name), loaded.snapshot,
                                          discovery=schedule, settings=self.settings, endpoints=self.endpoints)
        blocked = asyncio.Event()
        owner = self

        class Blocking(owner.factory):
            async def _request(self, *args):
                if len(owner.calls) == 1:
                    blocked.set()
                    await asyncio.Future()
                return await super()._request(*args)

        async def run():
            async with history:
                await discover(loaded, schedule, self.settings, self.endpoints, history,
                               clock=self.clock, transport_factory=Blocking)
        task = asyncio.create_task(run())
        await asyncio.wait_for(blocked.wait(), 5)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        return loaded, history

    async def continuation(self, parent, root, loaded, schedule, name="child"):
        return await RunHistory.resume_from(
            parent, root, self.config(loaded, schedule, name), loaded.snapshot,
            settings=self.settings, endpoints=self.endpoints, discovery=schedule)

    async def test_cancel_flushes_and_resume_preserves_unknowns_and_round_budget(self):
        schedule = DiscoverySettings(rounds=3, max_requests=10)
        with tempfile.TemporaryDirectory() as root:
            loaded, parent = await self.interrupted(root, schedule)
            before = {p.name: p.read_bytes() for p in parent.directory.iterdir()}
            summary = rebuild_summary(parent.directory).summary
            self.assertEqual((summary.actual_attempts, summary.successful_attempts, summary.unknown_attempts), (2, 1, 1))
            self.assertEqual(summary.stop_reason, "cancelled")
            self.assertEqual(len(self.calls), 1)
            state = inspect_resume(parent.directory, loaded.snapshot, schedule, self.settings, self.endpoints)
            self.assertEqual(state.completed_rounds, 1)
            self.assertEqual(state.spent_requests, 2)
            self.assertEqual(before, {p.name:p.read_bytes() for p in parent.directory.iterdir()})
            # Reloading identical input has a new read time and remains compatible.
            loaded = await pool()
            async with await self.continuation(parent.directory, root, loaded, schedule) as child:
                result = await discover(loaded, schedule, self.settings, self.endpoints, child,
                                        clock=Clock(), transport_factory=self.factory)
                rebuilt = await child.close(stop_reason=result["stop_reason"])
            self.assertEqual(result["actual_attempts"], 4)  # includes uncertain parent call
            self.assertEqual(result["prior_attempts"], 2)
            self.assertEqual(rebuilt.summary.actual_attempts, 2)
            self.assertEqual(rebuilt.summary.disposition, "completed")
            self.assertEqual(rebuild_summary(parent.directory).summary.disposition, "interrupted")
            for name, contents in before.items():
                self.assertEqual((parent.directory/name).read_bytes(), contents)
            self.assertEqual(child.manifest.resume.unknown_attempts, 1)
            a = [json.loads(line) for line in (parent.directory/'observations.jsonl').read_text().splitlines()]
            b = [json.loads(line) for line in (child.directory/'observations.jsonl').read_text().splitlines()]
            ids = lambda rows: {r['attempt']['attempt_id'] for r in rows if r['record_type']=='journal_intent'}
            probes = lambda rows: {r['attempt']['probe_id'] for r in rows if r['record_type']=='journal_intent'}
            self.assertFalse(ids(a) & ids(b))
            self.assertFalse(probes(a) & probes(b))
            with self.assertRaises(HistoryError):
                await self.continuation(parent.directory, root, loaded, schedule, "second-child")
            with self.assertRaises(HistoryError):
                inspect_resume(child.directory, loaded.snapshot, schedule, self.settings, self.endpoints)
            public = ''.join(p.read_text() for d in (parent.directory, child.directory) for p in d.iterdir())
            self.assertNotIn('synthetic-private', public)

    async def test_incompatible_inputs_schedule_endpoint_and_transport_rejected_without_writes(self):
        schedule = DiscoverySettings(rounds=3)
        with tempfile.TemporaryDirectory() as root:
            loaded, history = await self.interrupted(root, schedule)
            before = {p.name:p.read_bytes() for p in history.directory.iterdir()}
            variants = [
                (loaded.snapshot, replace(schedule, max_requests=2000), self.settings, self.endpoints),
                (loaded.snapshot, schedule, replace(self.settings, ip_family='ipv6'), self.endpoints),
                (loaded.snapshot, schedule, replace(self.settings, connection_policy='reuse'), self.endpoints),
                (loaded.snapshot, schedule, replace(self.settings, retries=5), self.endpoints),
                (loaded.snapshot, schedule, self.settings, (Endpoint('https://echo.example.com/other'),)),
                ((await pool(2)).snapshot, schedule, self.settings, self.endpoints),
            ]
            for snapshot, scheduling, settings, endpoints in variants:
                with self.subTest(settings=settings, scheduling=scheduling), self.assertRaises(HistoryError):
                    inspect_resume(history.directory, snapshot, scheduling, settings, endpoints)
            self.assertEqual(before, {p.name:p.read_bytes() for p in history.directory.iterdir()})

    async def test_active_writer_and_legacy_journal_cannot_resume(self):
        schedule = DiscoverySettings(rounds=2)
        loaded = await pool()
        with tempfile.TemporaryDirectory() as root:
            async with await RunHistory.create(root, self.config(loaded, schedule, 'active'), loaded.snapshot,
                                               settings=self.settings, endpoints=self.endpoints, discovery=schedule) as history:
                with self.assertRaises(HistoryError):
                    inspect_resume(history.directory, loaded.snapshot, schedule, self.settings, self.endpoints)
                await history.close(disposition='interrupted')
            path = history.directory/'manifest.json'
            path.write_text(replace(history.manifest, durable_intents=False).to_json())
            with self.assertRaises(HistoryError):
                inspect_resume(history.directory, loaded.snapshot, schedule, self.settings, self.endpoints)

    async def test_crash_boundaries_tail_recovery_and_corruption(self):
        schedule = DiscoverySettings(rounds=4)
        with tempfile.TemporaryDirectory() as root:
            loaded, history = await self.interrupted(root, schedule)
            lines = (history.directory/'observations.jsonl').read_bytes().splitlines(keepends=True)
            self.assertEqual([json.loads(l)['record_type'] for l in lines],
                             ['journal_intent', 'journal_attempt', 'journal_sweep', 'journal_intent', 'journal_end'])
            # A socket cannot start until the intent has a durable newline.
            cases = [(b'', 0, 0), (lines[0][:25], 0, 0),
                     (lines[0], 1, 1), (lines[0]+lines[1][:60], 1, 1),
                     (b''.join(lines[:2]), 1, 0), (b''.join(lines[:4]), 2, 1),
                     (b''.join(lines[:4])+lines[4][:25], 2, 1)]
            for i, (data, spent, unknown) in enumerate(cases):
                directory = Path(root)/f'crash-{i}'
                directory.mkdir()
                (directory/'manifest.json').write_text(replace(history.manifest, disposition='running').to_json())
                (directory/'observations.jsonl').write_bytes(data)
                state = inspect_resume(directory, loaded.snapshot, schedule, self.settings, self.endpoints)
                self.assertEqual((state.spent_requests, state.unknown_attempts), (spent, unknown))
                self.assertEqual((directory/'observations.jsonl').read_bytes(), data)
            bad = Path(root)/'crash-0'/'observations.jsonl'
            bad.write_bytes(b'{invalid}\n')
            with self.assertRaises(HistoryError):
                inspect_resume(bad.parent, loaded.snapshot, schedule, self.settings, self.endpoints)

    async def test_request_budget_counts_uncertain_attempt_and_does_not_reset(self):
        schedule = DiscoverySettings(rounds=20, max_requests=2)
        with tempfile.TemporaryDirectory() as root:
            loaded, parent = await self.interrupted(root, schedule)
            async with await self.continuation(parent.directory, root, loaded, schedule) as child:
                result = await discover(loaded, schedule, self.settings, self.endpoints, child,
                                        clock=Clock(), transport_factory=self.factory)
            self.assertEqual(result['stop_reason'], 'max_requests')
            self.assertEqual(result['actual_attempts'], 2)
            self.assertEqual(len(self.calls), 1)

    async def test_timed_deadline_includes_downtime_and_clock_rollback_is_rejected(self):
        schedule = DiscoverySettings(profile='timed', rounds=None, duration_seconds=100)
        with tempfile.TemporaryDirectory() as root:
            loaded, parent = await self.interrupted(root, schedule)
            path = parent.directory/'manifest.json'
            old = replace(parent.manifest, started_at=datetime.now(timezone.utc)-timedelta(seconds=101))
            path.write_text(old.to_json())
            async with await self.continuation(parent.directory, root, loaded, schedule) as child:
                result = await discover(loaded, schedule, self.settings, self.endpoints, child,
                                        clock=Clock(), transport_factory=self.factory)
            self.assertEqual(result['stop_reason'], 'duration')
            self.assertEqual(len(self.calls), 1)
            path.write_text(replace(old, started_at=datetime.now(timezone.utc)+timedelta(days=1)).to_json())
            with self.assertRaises(HistoryError):
                inspect_resume(parent.directory, loaded.snapshot, schedule, self.settings, self.endpoints)

    async def test_multiple_continuations_carry_all_prior_requests(self):
        schedule = DiscoverySettings(rounds=5, max_requests=10)
        with tempfile.TemporaryDirectory() as root:
            loaded, parent = await self.interrupted(root, schedule)
            async with await self.continuation(parent.directory, root, loaded, schedule) as child:
                # Finish one additional sweep, then stop without replaying it.
                async def stop_after_sweep(kind):
                    await RunHistory.finish_sweep(child, kind)
                    raise asyncio.CancelledError()
                child.finish_sweep = stop_after_sweep
                with self.assertRaises(asyncio.CancelledError):
                    await discover(loaded, schedule, self.settings, self.endpoints, child,
                                   clock=Clock(), transport_factory=self.factory)
                await child.close(disposition='interrupted', stop_reason='cancelled')
            state = inspect_resume(child.directory, loaded.snapshot, schedule, self.settings, self.endpoints)
            self.assertEqual((state.spent_requests, state.completed_rounds, state.unknown_attempts), (3, 2, 1))
            async with await self.continuation(child.directory, root, loaded, schedule, 'grandchild') as last:
                result = await discover(loaded, schedule, self.settings, self.endpoints, last,
                                        clock=Clock(), transport_factory=self.factory)
            self.assertEqual(result['actual_attempts'], 6)
            self.assertEqual(len(self.calls), 5)

    async def test_cancel_during_intent_fsync_never_starts_socket(self):
        schedule = DiscoverySettings(rounds=3)
        loaded = await pool()
        entered, release = threading.Event(), threading.Event()
        original = history_module._append_record

        def delayed(stream, record):
            if record.record_type == 'journal_intent':
                entered.set()
                if not release.wait(5):
                    raise OSError()
            original(stream, record)

        with tempfile.TemporaryDirectory() as root:
            owner = await RunHistory.create(root, self.config(loaded, schedule, 'before-socket'), loaded.snapshot,
                                            settings=self.settings, endpoints=self.endpoints, discovery=schedule)
            async def run():
                async with owner:
                    await discover(loaded, schedule, self.settings, self.endpoints, owner,
                                   clock=self.clock, transport_factory=self.factory)
            with patch.object(history_module, '_append_record', delayed):
                task = asyncio.create_task(run())
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                    task.cancel()
                finally:
                    release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            rebuilt = rebuild_summary(owner.directory)
            self.assertEqual((rebuilt.summary.actual_attempts, rebuilt.summary.unknown_attempts), (1, 1))
            self.assertEqual(self.calls, [])

    async def test_failed_intent_write_never_starts_request_or_claims_completion(self):
        schedule = DiscoverySettings(rounds=3)
        loaded = await pool()
        with tempfile.TemporaryDirectory() as root:
            owner = await RunHistory.create(root, self.config(loaded, schedule, 'disk-failure'), loaded.snapshot,
                                            settings=self.settings, endpoints=self.endpoints, discovery=schedule)
            with patch.object(history_module, '_append_record', side_effect=OSError()):
                with self.assertRaises(ExceptionGroup):
                    await discover(loaded, schedule, self.settings, self.endpoints, owner,
                                   clock=self.clock, transport_factory=self.factory)
            with self.assertRaises(HistoryError):
                await owner.close()
            self.assertEqual(self.calls, [])
            self.assertEqual(rebuild_summary(owner.directory).summary.disposition, 'interrupted')

    async def test_cancelled_retry_and_pilot_budget_remain_auditable(self):
        self.response = lambda t, e, n: None
        schedule = DiscoverySettings(rounds=5, pilot_rounds=1, max_requests=3)
        with tempfile.TemporaryDirectory() as root:
            loaded, parent = await self.interrupted(root, schedule)
            async with await self.continuation(parent.directory, root, loaded, schedule) as child:
                result = await discover(loaded, schedule, self.settings, self.endpoints, child,
                                        clock=Clock(), transport_factory=self.factory)
            self.assertEqual(result['actual_attempts'], 3)
            self.assertEqual(len(self.calls), 2)  # plus one cancelled unknown reservation
            intents = lambda h: [r for r in map(json.loads, (h.directory/'observations.jsonl').read_text().splitlines())
                                 if r['record_type']=='journal_intent']
            self.assertEqual([r['retry_number'] for r in intents(parent)], [0, 1])
            self.assertEqual([r['retry_number'] for r in intents(child)], [0])
            self.assertNotEqual(intents(parent)[0]['attempt']['probe_id'], intents(child)[0]['attempt']['probe_id'])


class SignalTests(unittest.IsolatedAsyncioTestCase):
    async def test_sigint_and_sigterm_drain_real_inflight_request(self):
        for sig, code in ((signal.SIGINT, 130), (signal.SIGTERM, 143)):
            with self.subTest(signal=sig), tempfile.TemporaryDirectory() as root:
                async with FakeProxy(responses=[(200, b'192.0.2.10', 5)]) as proxy:
                    path = Path(root)
                    (path/'pool.txt').write_text(proxy.url+'\n')
                    args = [sys.executable, '-B', '-m', 'aioproxycheck', 'discover', 'pool.txt',
                            '--endpoint', 'http://echo.example.com/ip', '--max-requests', '10',
                            '--rounds', '10', '--interval', '.001', '--rps', '1000', '--history-root', 'runs']
                    process = await asyncio.create_subprocess_exec(
                        *args, cwd=root,
                        env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'),
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                    try:
                        async with asyncio.timeout(10):
                            while not proxy.requests:
                                await asyncio.sleep(.01)
                        process.send_signal(sig)
                        stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
                        self.assertEqual(process.returncode, code, stderr.decode())
                        directory = next((path/'runs').iterdir())
                        rebuilt = rebuild_summary(directory)
                        self.assertEqual(rebuilt.summary.disposition, 'interrupted')
                        self.assertEqual(rebuilt.summary.unknown_attempts, 1)
                        self.assertEqual(rebuilt.summary.actual_attempts, 1)
                        self.assertEqual(len(proxy.requests), 1)
                        before = {p.name:p.read_bytes() for p in directory.iterdir()}
                        for options in (['--plan'], []):
                            continuation = await asyncio.create_subprocess_exec(
                                *args, '--resume', str(directory), *options, cwd=root,
                                env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'),
                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                            out, err = await asyncio.wait_for(continuation.communicate(), 10)
                            self.assertEqual(continuation.returncode, 0, err.decode())
                            report = json.loads(out)
                            if options:
                                self.assertEqual(report['remaining_requests'], 9)
                                self.assertEqual(before, {p.name:p.read_bytes() for p in directory.iterdir()})
                                self.assertEqual(len(proxy.requests), 1)
                            else:
                                self.assertEqual(report['discovery']['actual_attempts'], 10)
                                self.assertEqual(report['discovery']['prior_attempts'], 1)
                                self.assertEqual(report['summary']['actual_attempts'], 9)
                                self.assertEqual(report['summary']['disposition'], 'completed')
                        self.assertEqual(len(proxy.requests), 10)
                        for name, data in before.items():
                            self.assertEqual((directory/name).read_bytes(), data)
                    finally:
                        if process.returncode is None:
                            process.kill()
                            await process.wait()
