"""Check a list of proxies by dispatching async requests."""

import argparse
import asyncio
from pathlib import Path

from .geo import GeoEnricher

from .sources import add_source_arguments, load_cli_pool
from .utils import (DEFAULT_CHECK_URL, ConfigurationError, SafeArgumentParser,
                   get_ssl_context, get_starship, public_url, run_cli, validate_check_url)

PROXY_DIR = Path("proxy")
PROXY_TYPES = ("http", "socks4", "socks5")
TIMEOUT = 5


def parse_args():
    """Parse CLI args."""
    parser = SafeArgumentParser(
        description="Check proxies from files, stdin or configured sources.",
    )
    add_source_arguments(parser)
    parser.add_argument(
        "--proxy-type",
        "-t",
        choices=PROXY_TYPES,
        default="http",
        help="Proxy type for entries without scheme (default: http)",
    )
    parser.add_argument(
        "--iterations",
        "-i",
        type=int,
        default=1,
        help="Number of check iterations (default: 1)",
    )
    parser.add_argument(
        "--resolve-location",
        dest="resolve_location",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Resolve country code for each proxy IP in output (default: true)",
    )
    parser.add_argument(
        "--check-url",
        default=DEFAULT_CHECK_URL,
        help=(
            "URL used to detect proxy egress IP "
            "(default: https://api.myip.com)"
        ),
    )
    return parser.parse_args()


async def main():
    """Run proxy checks from a file and print aggregate results."""
    args = parse_args()
    if args.iterations < 1:
        raise ConfigurationError("Iterations must be >= 1.")
    validate_check_url(args.check_url)

    tasks = []
    total_oks = 0
    total_bads = 0
    observed_ips = set()

    pool = await load_cli_pool(args, legacy_directory=PROXY_DIR)
    if args.inspect_input:
        print(pool.snapshot.to_json())
        return
    proxy_list = list(pool.routing_urls)
    skipped_lines = pool.snapshot.skipped_count
    get_ssl_context()

    print(f"Loaded {len(proxy_list)} proxies from pool {pool.snapshot.pool_id} (proxy_type={args.proxy_type})")
    print(f"Check URL: {public_url(args.check_url)}")
    if skipped_lines:
        print(f"Skipped {skipped_lines} non-proxy lines (headers/comments/empty).")
    if pool.snapshot.duplicate_count:
        print(f"Retained {pool.snapshot.duplicate_count} duplicate proxy entries.")

    for iteration in range(1, args.iterations + 1):
        tasks = [get_starship(proxy, check_url=args.check_url) for proxy in proxy_list]
        oks = 0
        bads = 0
        print(f"Iteration {iteration}/{args.iterations}")
        results = await asyncio.gather(*tasks)

        for result in results:
            if result['status']:
                message = result.get('message')
                if isinstance(message, dict) and 'ip' in message:
                    observed_ips.add(message['ip'])
                    print(f"OK: {result['proxy']}: {message}")
                    oks += 1
                else:
                    print(f"BAD: {result['proxy']}: {message}")
                    bads += 1
            else:
                print(f"BAD: {result['proxy']}: {result['message']}")
                bads += 1

        total_oks += oks
        total_bads += bads
        oks_percent = round(oks / len(proxy_list) * 100)
        bads_percent = round(bads / len(proxy_list) * 100)
        print(f"Iteration {iteration} result: OKS: {oks}({oks_percent}%) / BADS: {bads}({bads_percent}%)")

    if args.resolve_location:
        async with GeoEnricher() as geo:
            countries = await geo.enrich(sorted(observed_ips))
        for ip, country in countries.items():
            print(f"IP: {ip} ({country})")

    total_checks = total_oks + total_bads
    total_oks_percent = round(total_oks / total_checks * 100) if total_checks else 0
    total_bads_percent = round(total_bads / total_checks * 100) if total_checks else 0
    print(
        f"FINAL ({args.iterations} iterations): "
        f"OKS: {total_oks}({total_oks_percent}%) / BADS: {total_bads}({total_bads_percent}%)"
    )
