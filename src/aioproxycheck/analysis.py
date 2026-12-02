"""Offline set operations on empirical egress evidence; never pool inference."""

from dataclasses import dataclass
from datetime import datetime
import ipaddress
from typing import ClassVar

from .contracts import ContractError, Observation, Record, _require, _token
from .sources import _digest


def address(value):
    """Strict, credential-safe parsing, including rejection of scoped IPv6."""
    try:
        _require(type(value) is str and "%" not in value)
        return ipaddress.ip_address(value)
    except (ValueError, TypeError):
        raise ContractError("Invalid inventory address.") from None


def exact_ranges(addresses):
    """Maximal inclusive ranges; callers supply one address family."""
    ordered = sorted(set(addresses), key=int)
    if not ordered:
        return []
    _require(len({a.version for a in ordered}) == 1)
    start = end = ordered[0]
    result = []
    for item in ordered[1:]:
        if int(item) == int(end) + 1:
            end = item
        else:
            result.append((start, end))
            start = end = item
    result.append((start, end))
    return result


class InventoryBuilder:
    """Memory scales with unique IPs, not attempts; input is consumed once."""

    def __init__(self):
        self.addresses = {4: set(), 6: set()}
        self.counts = {4: 0, 6: 0}
        self.first = self.last = None
        self.unknown_times = 0

    def add(self, observation):
        _require(type(observation) is Observation)
        self.add_ip(observation.egress_ip)
        when = observation.observed_at
        if when is None:
            self.unknown_times += 1
        else:
            self.first = min(self.first, when) if self.first is not None else when
            self.last = max(self.last, when) if self.last is not None else when

    def add_ip(self, value):
        ip = address(value)
        self.addresses[ip.version].add(ip)
        self.counts[ip.version] += 1

    def inventory(self, *, ipv4_prefix=24, ipv6_prefix=64):
        families = {}
        for family, prefix in ((4, ipv4_prefix), (6, ipv6_prefix)):
            _require(type(prefix) is int and 0 <= prefix <= (32 if family == 4 else 128))
            ips = sorted(self.addresses[family], key=int)
            ranges = exact_ranges(ips)
            groups = {}
            for ip in ips:
                network = ipaddress.ip_network((ip, prefix), strict=False)
                groups[network] = groups.get(network, 0) + 1
            families[f"ipv{family}"] = {
                "observation_count": self.counts[family], "unique_address_count": len(ips),
                "addresses": [str(ip) for ip in ips],
                "exact_ranges": [{"first": str(start), "last": str(end),
                                  "address_count": int(end) - int(start) + 1}
                                 for start, end in ranges],
                "exact_cidrs": [str(network) for start, end in ranges
                                for network in ipaddress.summarize_address_range(start, end)],
                "covering_groups": {
                    "prefix_length": prefix, "proves_pool_membership": False,
                    "networks": [{"cidr": str(network), "observed_unique_count": groups[network]}
                                 for network in sorted(groups, key=lambda n: int(n.network_address))]},
            }
        return {"observation_count": sum(self.counts.values()),
                "unique_address_count": sum(len(ips) for ips in self.addresses.values()),
                **families}


def observed_inventory(values, *, ipv4_prefix=24, ipv6_prefix=64):
    """Count address observations and derive exact sets without expanding gaps."""
    builder = InventoryBuilder()
    for value in values:
        builder.add_ip(value)
    return builder.inventory(ipv4_prefix=ipv4_prefix, ipv6_prefix=ipv6_prefix)


@dataclass(frozen=True, kw_only=True)
class DeclaredInventory(Record):
    """Caller-supplied, dated source claim, separate from empirical evidence.

    source_id is a nonsecret label; fingerprint identifies the source snapshot.
    Only canonical strict CIDRs are accepted, with overlaps counted once.
    """

    record_type: ClassVar[str] = "declared_inventory"
    pool_id: str
    source_id: str
    source_fingerprint: str
    declared_at: datetime
    cidrs: tuple[str, ...]

    def _validate(self):
        _token(self.pool_id)
        _token(self.source_id)
        _digest(self.source_fingerprint)
        _require(self.declared_at is not None)
        try:
            _require(all("%" not in cidr and "/" in cidr for cidr in self.cidrs))
            networks = {ipaddress.ip_network(cidr, strict=True) for cidr in self.cidrs}
        except (ValueError, TypeError):
            raise ContractError("Invalid declared inventory.") from None
        object.__setattr__(self, "cidrs", tuple(str(n) for n in sorted(
            networks, key=lambda n: (n.version, int(n.network_address), n.prefixlen))))


def declared_coverage(builder, declaration):
    """Arithmetic coverage of a claim; never enumerate a declared allocation."""
    _require(type(declaration) is DeclaredInventory)
    families = {}
    for family in (4, 6):
        networks = list(ipaddress.collapse_addresses(
            n for cidr in declaration.cidrs if (n := ipaddress.ip_network(cidr)).version == family))
        observed = builder.addresses[family]
        covered = sum(any(ip in n for n in networks) for ip in observed)
        declared_count = sum(n.num_addresses for n in networks)
        families[f"ipv{family}"] = {
            "declared_address_count": declared_count,
            "observed_unique_in_declared": covered,
            "observed_unique_outside_declared": len(observed) - covered,
            "declared_not_observed_count": declared_count - covered,
        }
    return {"declaration": declaration.to_dict(), "coverage": families,
            "independently_verified": False, "proves_pool_completeness": False}
