"""Offline boundaries for versioned, credential-safe measurement evidence."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
import json
import unittest

from aioproxycheck import Attempt, Observation, Probe, ProxySpec, RunConfig, RunSummary
from aioproxycheck.contracts import ContractError
from aioproxycheck.utils import public_proxy


UTC = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
PRIVATE_URL = "socks5h://demo:synthetic%3Apassword@proxy.example.com:1080"
SPEC = ProxySpec.from_url(PRIVATE_URL)


def attempt(**changes):
    return Attempt(run_id="run-1", probe_id="probe-1", attempt_id="attempt-1",
                   proxy_id=SPEC.proxy_id, endpoint="https://echo.example.com", **changes)


class ContractTests(unittest.TestCase):
    def test_every_contract_round_trips_with_explicit_schema_and_kind(self):
        records = [
            SPEC,
            RunConfig(run_id="run-1", proxy_ids=(SPEC.proxy_id,), endpoints=("https://echo.example.com",),
                      concurrency=2, retries=1, timeout_seconds=5, engine="aiohttp", dns_mode="remote"),
            Probe(run_id="run-1", probe_id="probe-1", proxy_id=SPEC.proxy_id,
                  endpoint="https://echo.example.com", scheduled_at=UTC),
            attempt(attempt_number=1, started_at=UTC, duration_seconds=0.125, success=True, http_status=200),
            Observation(run_id="run-1", attempt_id="attempt-1", proxy_id=SPEC.proxy_id,
                        egress_ip="2001:0db8:0:0:0:0:0:1", observed_at=UTC),
            RunSummary(run_id="run-1", disposition="completed", logical_probes=1, actual_attempts=2,
                       successful_attempts=1, failed_attempts=1, unique_egress_ips=1,
                       started_at=UTC, ended_at=UTC + timedelta(seconds=1), duration_seconds=1.5),
        ]
        for record in records:
            with self.subTest(record=type(record).__name__):
                data = record.to_dict()
                self.assertEqual(data["schema_version"], 1)
                self.assertEqual(data["record_type"], record.record_type)
                self.assertEqual(type(record).from_json(record.to_json()), record)
                self.assertEqual(type(record).from_dict(data), record)
                self.assertEqual(record.to_json(), type(record).from_json(record.to_json()).to_json())
        self.assertEqual(records[4].egress_ip, "2001:db8::1")
        self.assertEqual(records[3].to_dict()["started_at"], "2026-01-02T03:04:05Z")

    def test_identity_is_canonical_stable_distinct_and_contains_no_routing_credentials(self):
        other = ProxySpec.from_url(PRIVATE_URL.replace("demo:", "another:"))
        self.assertNotEqual(SPEC.proxy_id, other.proxy_id)
        self.assertEqual(SPEC, ProxySpec.from_url(PRIVATE_URL.replace("synthetic%3A", "synthetic%3a")))
        self.assertEqual(public_proxy(PRIVATE_URL).split()[0], SPEC.proxy_id)
        self.assertEqual((SPEC.protocol, SPEC.dns_mode), ("socks5", "remote"))
        self.assertNotEqual(SPEC, ProxySpec.from_url(PRIVATE_URL.replace("socks5h", "socks5")))
        for text in (SPEC.to_json(), repr(SPEC), public_proxy(PRIVATE_URL)):
            for private in ("demo", "synthetic", "password", "@"):
                self.assertNotIn(private, text)
        with self.assertRaises(FrozenInstanceError):
            SPEC.gateway_port = 80

    def test_historical_absence_remains_unknown_and_null_round_trips(self):
        data = attempt().to_dict()
        for field in ("engine", "engine_version", "protocol", "dns_mode", "ip_family",
                      "connection_policy", "started_at", "duration_seconds", "attempt_number", "success"):
            data.pop(field)
        restored = Attempt.from_dict(data)
        self.assertIsNone(restored.started_at)
        self.assertIsNone(restored.duration_seconds)
        self.assertIsNone(restored.engine)
        self.assertIsNone(restored.protocol)
        self.assertIsNone(restored.success)
        self.assertIsNone(restored.attempt_number)
        self.assertEqual(restored, Attempt.from_dict(restored.to_dict()))
        with self.assertRaises(ContractError):
            Attempt.from_dict({**data, "attempt_id": None})
        with self.assertRaises(ContractError):
            Attempt.from_dict({k: v for k, v in data.items() if k != "attempt_id"})

    def test_schema_type_and_unknown_field_validation_is_strict(self):
        data = attempt().to_dict()
        invalid = [
            {**data, "schema_version": 2}, {**data, "schema_version": True},
            {k: v for k, v in data.items() if k != "schema_version"},
            {**data, "record_type": "observation"}, {**data, "private_url": PRIVATE_URL},
            {**data, "duration_seconds": "0.1"}, {**data, "duration_seconds": True},
            {**data, "duration_seconds": float("nan")}, {**data, "duration_seconds": float("inf")},
            {**data, "duration_seconds": -1}, {**data, "attempt_number": True},
            {**data, "attempt_number": 0}, {**data, "success": 1},
            {**data, "http_status": 600}, {**data, "http_status": 99},
            {**data, "success": True, "error_stage": "dns"},
            {**data, "error_stage": PRIVATE_URL}, {**data, "protocol": "ftp"},
            {**data, "dns_mode": "implicit"}, {**data, "ip_family": "ipv5"},
            {**data, "connection_policy": "unspecified"},
            {**data, "proxy_id": PRIVATE_URL}, {**data, "engine": PRIVATE_URL},
        ]
        for record in invalid:
            with self.assertRaises(ContractError) as error:
                Attempt.from_dict(record)
            self.assertEqual(str(error.exception), "Invalid measurement record.")
        for text in ("{", "null", "[]", json.dumps(PRIVATE_URL)):
            with self.assertRaises(ContractError):
                Attempt.from_json(text)

    def test_direct_constructors_validate_types_and_semantics(self):
        for changes in ({"schema_version": True}, {"success": 1}, {"duration_seconds": -0.1},
                        {"started_at": "2026-01-02T03:04:05Z"}, {"duration_seconds": 10**400}):
            with self.assertRaises(ContractError):
                attempt(**changes)
        for changes in ({"gateway_port": True}, {"gateway_host": "user:password@example.com"},
                        {"protocol": "socks4"}, {"dns_mode": "local"}):
            with self.assertRaises(ContractError):
                replace(SPEC, **changes)
        for url in (None, "ftp://proxy.example.com:21", "http://demo:synthetic@host:99999"):
            with self.assertRaises(ContractError) as error:
                ProxySpec.from_url(url)
            self.assertNotIn("synthetic", str(error.exception))
        with self.assertRaises(ContractError):
            ProxySpec.from_url("proxy.example.com:8080", default_proxy_type=None)

    def test_utc_wall_evidence_and_monotonic_elapsed_are_independent(self):
        for time in (datetime(2026, 1, 1), UTC.astimezone(timezone(timedelta(hours=2)))):
            with self.assertRaises(ContractError):
                attempt(started_at=time)
        for time in ("2026-01-01T00:00:00", "2026-01-01T02:00:00+02:00", "yesterday"):
            with self.assertRaises(ContractError):
                Attempt.from_dict({**attempt().to_dict(), "started_at": time})
        # A backwards wall adjustment does not invalidate measured elapsed time.
        summary = RunSummary(run_id="run-1", disposition="completed", logical_probes=1,
                             actual_attempts=1, successful_attempts=1, failed_attempts=0,
                             unique_egress_ips=1, started_at=UTC,
                             ended_at=UTC - timedelta(seconds=5), duration_seconds=0.125)
        self.assertEqual(summary.duration_seconds, 0.125)

    def test_endpoint_origins_and_ip_evidence_reject_secrets_and_malformed_values(self):
        for endpoint in ("https://user:synthetic@example.com", "https://example.com/?token=synthetic",
                         "https://example.com/private", "https://example.com/#synthetic", "file:///tmp/x",
                         "https://example.com:99999", "https://bad host", "https://example.com\n"):
            with self.assertRaises(ContractError):
                replace(attempt(), endpoint=endpoint)
        self.assertEqual(replace(attempt(), endpoint="https://[2001:db8::1]:443").endpoint,
                         "https://[2001:db8::1]:443")
        for ip in ("example.com", "192.0.2.999", "fe80::1%en0", "192.0.2.1/32"):
            with self.assertRaises(ContractError):
                Observation(run_id="run", attempt_id="a", proxy_id=SPEC.proxy_id, egress_ip=ip)

    def test_summary_accounting_and_run_configuration_bounds(self):
        summary = RunSummary(run_id="r", disposition="interrupted", logical_probes=1, actual_attempts=3,
                             successful_attempts=1, failed_attempts=1, unknown_attempts=1, unique_egress_ips=1)
        for changes in ({"actual_attempts": 2}, {"unique_egress_ips": 2}, {"logical_probes": -1},
                        {"actual_attempts": True}, {"disposition": "complete"}):
            with self.assertRaises(ContractError):
                replace(summary, **changes)
        config = RunConfig(run_id="r", proxy_ids=(SPEC.proxy_id, SPEC.proxy_id),
                           endpoints=("https://echo.example.com",))
        # Duplicate pool rows are retained; they are not separate egress claims.
        self.assertEqual(len(config.proxy_ids), 2)
        for changes in ({"concurrency": 0}, {"retries": -1}, {"timeout_seconds": 0},
                        {"max_requests": 0}, {"proxy_ids": [SPEC.proxy_id]}):
            with self.assertRaises(ContractError):
                replace(config, **changes)
