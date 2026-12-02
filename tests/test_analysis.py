"""Exact set equivalence and source-claim separation using synthetic addresses."""

from datetime import datetime, timezone
import ipaddress
import random
import unittest

from aioproxycheck.analysis import (DeclaredInventory, InventoryBuilder, declared_coverage,
                                   observed_inventory)
from aioproxycheck.contracts import ContractError


class InventoryTests(unittest.TestCase):
    def assert_exact(self, values):
        result = observed_inventory(iter(values))
        expected = {ipaddress.ip_address(v) for v in values}
        self.assertEqual(result["observation_count"], len(values))
        self.assertEqual(result["unique_address_count"], len(expected))
        for family in (4, 6):
            group = result[f"ipv{family}"]
            wanted = {ip for ip in expected if ip.version == family}
            expanded = {ip for cidr in group["exact_cidrs"] for ip in ipaddress.ip_network(cidr)}
            self.assertEqual(expanded, wanted)
            # Inclusive ranges preserve network and broadcast addresses too.
            ranges = {ipaddress.ip_address(n) if family == 4 else ipaddress.IPv6Address(n)
                      for r in group["exact_ranges"]
                      for n in range(int(ipaddress.ip_address(r["first"])),
                                     int(ipaddress.ip_address(r["last"])) + 1)}
            self.assertEqual(ranges, wanted)
            self.assertEqual(group["addresses"], [str(ip) for ip in sorted(wanted, key=int)])
            self.assertEqual(sum(r["address_count"] for r in group["exact_ranges"]), len(wanted))
        return result

    def test_boundaries_disjoint_numeric_order_and_duplicates(self):
        result = self.assert_exact(["203.0.113.255", "203.0.113.2", "203.0.113.0",
                                   "203.0.113.10", "203.0.113.1", "203.0.113.2"])
        self.assertEqual(result["ipv4"]["exact_cidrs"],
                         ["203.0.113.0/31", "203.0.113.2/32", "203.0.113.10/32", "203.0.113.255/32"])
        covering = result["ipv4"]["covering_groups"]
        self.assertFalse(covering["proves_pool_membership"])
        self.assertEqual(covering["networks"], [{"cidr": "203.0.113.0/24", "observed_unique_count": 5}])

    def test_full_block_retains_all_256_addresses(self):
        result = self.assert_exact([str(ip) for ip in ipaddress.ip_network("192.0.2.0/24")])
        self.assertEqual(result["ipv4"]["exact_cidrs"], ["192.0.2.0/24"])

    def test_mixed_families_ipv6_canonicalization_and_extremes(self):
        values = ["2001:0db8:0000:0000:0000:0000:0000:0001", "2001:db8::1", "2001:db8::",
                  "2001:db8::2", "2001:db8::ffff", "192.0.2.0", "::", "0.0.0.0",
                  "255.255.255.255", "ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff", "::ffff:192.0.2.1"]
        result = self.assert_exact(values)
        self.assertEqual(result["ipv6"]["observation_count"], 8)
        self.assertEqual(result["ipv6"]["unique_address_count"], 7)

    def test_empty_and_singletons(self):
        self.assert_exact([])
        self.assert_exact(["192.0.2.255"])
        self.assert_exact(["2001:db8::255"])

    def test_deterministic_randomized_set_equivalence(self):
        rng = random.Random(2026)
        for _ in range(30):
            values = [str(ipaddress.IPv4Address(int(ipaddress.IPv4Address("192.0.2.0")) + rng.randrange(256)))
                      for _ in range(90)]
            values += [str(ipaddress.IPv6Address(int(ipaddress.IPv6Address("2001:db8::")) + rng.randrange(256)))
                       for _ in range(90)]
            self.assert_exact(values)

    def test_invalid_values_and_prefixes_are_safe(self):
        for value in ["http://demo:synthetic-secret@example.com", "fe80::1%en0", "192.0.2.1/24", 1, None]:
            with self.assertRaises(ContractError) as caught:
                observed_inventory([value])
            self.assertNotIn("synthetic-secret", str(caught.exception))
        for kwargs in [dict(ipv4_prefix=33), dict(ipv6_prefix=-1), dict(ipv4_prefix=True)]:
            with self.assertRaises(ContractError):
                observed_inventory([], **kwargs)

    def declaration(self, **kwargs):
        return DeclaredInventory(pool_id="test", source_id="provider-snapshot",
                                 source_fingerprint="a" * 64, declared_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                                 cidrs=kwargs.pop("cidrs", ("192.0.2.0/24", "192.0.2.0/25", "2001:db8::/32")),
                                 **kwargs)

    def test_dated_declared_coverage_deduplicates_overlaps_without_expansion(self):
        declaration = self.declaration()
        self.assertEqual(DeclaredInventory.from_json(declaration.to_json()), declaration)
        builder = InventoryBuilder()
        for ip in ["192.0.2.0", "192.0.2.255", "192.0.2.255", "203.0.113.1", "2001:db8::1"]:
            builder.add_ip(ip)
        result = declared_coverage(builder, declaration)
        self.assertEqual(result["coverage"]["ipv4"], dict(declared_address_count=256,
            observed_unique_in_declared=2, observed_unique_outside_declared=1, declared_not_observed_count=254))
        self.assertEqual(result["coverage"]["ipv6"]["declared_address_count"], 2 ** 96)
        self.assertFalse(result["independently_verified"])
        self.assertFalse(result["proves_pool_completeness"])
        self.assertEqual(result["declaration"]["declared_at"], "2026-01-01T00:00:00Z")

    def test_declarations_require_safe_scoped_dated_provenance(self):
        good = self.declaration().to_dict()
        for key, value in [("declared_at", None), ("declared_at", "2026-01-01T00:00:00"),
                           ("source_id", "https://provider.example.com/?token=synthetic-secret"),
                           ("source_fingerprint", ""), ("pool_id", ""),
                           ("cidrs", ["192.0.2.1/24"]), ("cidrs", ["fe80::%en0/64"])]:
            with self.assertRaises(ContractError):
                DeclaredInventory.from_dict(dict(good, **{key: value}))
