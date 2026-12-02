"""Synthetic multi-run identities, compatibility and partial journal acceptance."""

from dataclasses import replace
import io
import ipaddress
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from aioproxycheck.comparison import CompatibilityError, compare_runs, main
from aioproxycheck.contracts import Attempt, ContractError, Observation, RunConfig
from aioproxycheck.history import HistoryError, RunHistory, _settings_fingerprint
from aioproxycheck.sources import PoolConfig, SourceConfig, load_pool
from aioproxycheck.transport import AttemptResult, Endpoint, TransportSettings


class ComparisonTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.number = 0

    async def run_fixture(self, values, *, pool_id="test", host="proxy.example.com",
                          password="synthetic-secret", settings=None, interrupted=False, suffix=""):
        self.number += 1
        pool = await load_pool(PoolConfig(pool_id=pool_id, sources=(SourceConfig(
            source_id="input", kind="stdin", location="-"),)),
            stdin=io.StringIO(f"http://demo:{password}@{host}:8080\n" + suffix))
        endpoint = Endpoint("https://echo.example.com/private?token=synthetic-token")
        proxy = pool.snapshot.proxies[0]
        config = RunConfig(run_id=f"run-{self.number}", pool_id=pool_id,
                           proxy_ids=(proxy.proxy_id,), endpoints=(endpoint.origin,))
        owner = await RunHistory.create(self.root, config, pool.snapshot,
            settings=settings or TransportSettings(), endpoints=(endpoint,))
        for i, ip in enumerate(values):
            config = owner.manifest.config
            attempt = Attempt(run_id=config.run_id, probe_id=f"probe-{i}", attempt_id=f"attempt-{i}",
                proxy_id=proxy.proxy_id, endpoint=endpoint.origin, endpoint_id=endpoint.endpoint_id,
                attempt_number=1, success=True, duration_seconds=0.01,
                engine=config.engine, engine_version=config.engine_version, protocol=proxy.protocol,
                dns_mode=proxy.dns_mode, ip_family=config.ip_family, connection_policy=config.connection_policy)
            obs = Observation(run_id=config.run_id, attempt_id=attempt.attempt_id,
                              proxy_id=proxy.proxy_id, egress_ip=ip)
            await owner.append(AttemptResult(attempt, obs, False, 0))
        await owner.close(disposition="interrupted" if interrupted else "completed")
        return owner.directory

    def exact(self, exported):
        result = set()
        self.assertNotIn("observation_count", exported)
        for family in ("ipv4", "ipv6"):
            part = exported[family]
            values = set(part["addresses"])
            self.assertEqual({str(ip) for cidr in part["exact_cidrs"]
                              for ip in ipaddress.ip_network(cidr)}, values)
            self.assertEqual(part["unique_address_count"], len(values))
            self.assertEqual(sum(r["address_count"] for r in part["exact_ranges"]), len(values))
            self.assertEqual(sum(g["observed_unique_count"] for g in part["covering_groups"]["networks"]), len(values))
            result.update(values)
        self.assertEqual(exported["unique_address_count"], len(result))
        return result

    async def test_three_run_pairwise_cumulative_membership_and_network_identities(self):
        values = [["192.0.2.0", "192.0.2.1", "192.0.2.255", "2001:0db8::1", "192.0.2.0"],
                  ["192.0.2.1", "192.0.2.2", "2001:db8::1"],
                  ["192.0.2.1", "203.0.113.0", "2001:db8::2"]]
        paths = [await self.run_fixture(v) for v in values]
        before = {p: p.read_bytes() for directory in paths for p in directory.iterdir()}
        with patch("socket.socket.connect", side_effect=AssertionError("no network")):
            result = compare_runs(paths, strict=True)
        self.assertEqual(before, {p: p.read_bytes() for directory in paths for p in directory.iterdir()})
        self.assertTrue(result["compatibility"]["strict_compatible"])
        self.assertEqual(result["runs"][0]["summary"]["successful_attempts"], 5)
        sets = [{str(ipaddress.ip_address(ip)) for ip in v} for v in values]
        self.assertEqual(self.exact(result["union"]), set.union(*sets))
        self.assertEqual(self.exact(result["intersection"]), set.intersection(*sets))
        for pair in result["pairwise"]:
            i, j = (result["run_order"].index(pair[k]) for k in ("baseline_run_id", "run_id"))
            common, added, missing = (self.exact(pair[k]) for k in
                                      ("intersection", "additions", "not_observed_again"))
            self.assertEqual(common | added, sets[j])
            self.assertEqual(common | missing, sets[i])
            self.assertFalse(common & added or common & missing or added & missing)
        seen = set()
        for row, values in zip(result["cumulative"], sets):
            self.assertEqual(self.exact(row["newly_observed"]), values - seen)
            seen |= values
            self.assertEqual(row["cumulative_unique_count"], len(seen))
        for row in result["membership"]:
            self.assertEqual(row["run_count"], sum(row["address"] in values for values in sets))
            self.assertEqual(row["run_count"], len(row["run_ids"]))
        self.assertEqual(sum(r["address_count"] for r in result["membership_counts"]), len(seen))
        self.assertEqual(sum(r["address_count"] * r["run_count"] for r in result["membership_counts"]),
                         sum(map(len, sets)))
        for row in result["covering_networks"]["networks"]:
            net = ipaddress.ip_network(row["cidr"])
            self.assertEqual(row["union_count"], sum(ipaddress.ip_address(ip) in net for ip in seen))
            self.assertEqual(row["intersection_count"],
                             sum(ipaddress.ip_address(ip) in net for ip in set.intersection(*sets)))
            for run_id, count in row["run_counts"].items():
                self.assertEqual(count, sum(ipaddress.ip_address(ip) in net
                                           for ip in sets[result["run_order"].index(run_id)]))
        text = json.dumps(result)
        for secret in ("synthetic-secret", "synthetic-token", "/private", "removed_from_pool"):
            self.assertNotIn(secret, text)
        self.assertIn("sampling variation", text)

    async def test_arbitrary_n_empty_disjoint_and_randomized_runs(self):
        rng = random.Random(10)
        sets = [set()] + [{f"192.0.2.{rng.randrange(16)}" for _ in range(8)} for _ in range(6)]
        paths = [await self.run_fixture(sorted(v)) for v in sets]
        result = compare_runs(paths)
        self.assertEqual(len(result["pairwise"]), 21)
        self.assertEqual(self.exact(result["union"]), set.union(*sets))
        self.assertEqual(self.exact(result["intersection"]), set())
        for pair in result["pairwise"]:
            i, j = (result["run_order"].index(pair[k]) for k in ("baseline_run_id", "run_id"))
            self.assertEqual(self.exact(pair["additions"]), sets[j] - sets[i])
            self.assertEqual(self.exact(pair["not_observed_again"]), sets[i] - sets[j])
        disjoint = await self.run_fixture(["203.0.113.255"])
        two = compare_runs([paths[1], disjoint])
        self.assertEqual(self.exact(two["intersection"]), set())
        self.assertEqual(self.exact(two["pairwise"][0]["additions"]), {"203.0.113.255"})

    async def test_pool_credentials_settings_and_raw_input_are_distinct_differences(self):
        baseline = await self.run_fixture(["192.0.2.1"])
        cases = [({"password": "synthetic-other"}, {"credential_fingerprint", "input_fingerprint"}),
                 ({"host": "other.example.com"}, {"membership_fingerprint", "credential_fingerprint", "input_fingerprint"}),
                 ({"pool_id": "other"}, {"pool_id", "configuration_fingerprint"}),
                 ({"suffix": "# synthetic comment\n"}, {"input_fingerprint"}),
                 ({"settings": TransportSettings(connection_policy="reuse")}, {"settings_fingerprint"})]
        for options, expected in cases:
            other = await self.run_fixture(["192.0.2.1"], **options)
            result = compare_runs([baseline, other])
            self.assertEqual(set(result["compatibility"]["differences"][0]["differing_fields"]), expected)
            self.assertEqual(self.exact(result["pairwise"][0]["additions"]), set())
            with self.assertRaises(CompatibilityError):
                compare_runs([baseline, other], strict=True)

    async def test_engine_and_software_differences_and_unsupported_schema(self):
        paths = [await self.run_fixture([]) for _ in range(2)]
        manifest_path = paths[1] / "manifest.json"
        from aioproxycheck.history import RunManifest
        manifest = RunManifest.from_json(manifest_path.read_text())
        config = replace(manifest.config, engine_version="synthetic-version")
        manifest = replace(manifest, config=config, software_version="synthetic-software",
                           settings_fingerprint=_settings_fingerprint(config, manifest.policy, manifest.discovery))
        manifest_path.write_text(manifest.to_json())
        result = compare_runs(paths)
        self.assertEqual(set(result["compatibility"]["differences"][0]["differing_fields"]),
                         {"engine_version", "software_version", "settings_fingerprint"})
        data = manifest.to_dict()
        data["schema_version"] = 999
        manifest_path.write_text(json.dumps(data))
        with self.assertRaises(HistoryError):
            compare_runs(paths)

    async def test_interrupted_corrupt_and_missing_terminal_runs_remain_visible(self):
        complete = await self.run_fixture(["192.0.2.1", "192.0.2.2"])
        partial = await self.run_fixture(["192.0.2.1"], interrupted=True)
        journal = partial / "observations.jsonl"
        original = journal.read_bytes()
        variants = [(original, []), (original.splitlines(keepends=True)[0], ["missing_terminal_record"]),
                    (original.splitlines(keepends=True)[0] + b'{"private":', ["truncated_tail"]),
                    (original.splitlines(keepends=True)[0] + b'{}\n', ["invalid_journal_record"])]
        for data, issues in variants:
            journal.write_bytes(data)
            result = compare_runs([complete, partial])
            self.assertEqual(result["compatibility"]["incomplete_run_ids"], ["run-2"])
            self.assertEqual(result["runs"][1]["journal_issues"], issues)
            self.assertEqual(self.exact(result["pairwise"][0]["not_observed_again"]), {"192.0.2.2"})
            with self.assertRaises(CompatibilityError):
                compare_runs([complete, partial], strict=True)
            self.assertEqual(journal.read_bytes(), data)

    async def test_cli_dispatch_exact_exports_errors_and_input_order(self):
        paths = [await self.run_fixture([ip]) for ip in ("192.0.2.0", "192.0.2.255")]
        script = "import sys; sys.addaudithook(lambda event, args: (_ for _ in ()).throw(RuntimeError('network forbidden')) if event in {'socket.connect', 'socket.getaddrinfo', 'socket.sendto'} else None); from aioproxycheck.cli import main; raise SystemExit(main())"
        done = subprocess.run([sys.executable, "-B", "-c", script, "compare", *map(str, paths), "--strict"],
                              cwd=self.root, capture_output=True, text=True, timeout=15)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.exact(json.loads(done.stdout)["union"]), {"192.0.2.0", "192.0.2.255"})
        self.assertFalse((self.root / "actions.log").exists())
        reversed_result = compare_runs(reversed(paths))
        self.assertEqual(self.exact(reversed_result["pairwise"][0]["additions"]), {"192.0.2.0"})
        for args, expected in [([str(paths[0])], 2), ([str(p) for p in [paths[0], paths[0]]], 2),
                               ([str(self.root / "synthetic-secret"), str(paths[1])], 1),
                               ([*map(str, paths), "--ipv6-prefix", "129"], 2)]:
            with patch("sys.stderr", new_callable=io.StringIO) as err:
                self.assertEqual(main(args), expected)
            self.assertNotIn("synthetic-secret", err.getvalue())
        other = await self.run_fixture([], settings=TransportSettings(retries=0))
        with patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(main([str(paths[0]), str(other), "--strict"]), 2)
        self.assertEqual(json.loads(err.getvalue())["error"], "incompatible_experiments")
        with self.assertRaises(ContractError):
            compare_runs([])
