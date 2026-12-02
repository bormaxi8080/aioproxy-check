"""Check a forwarded proxy by dispatching multiple async requests."""

import asyncio
import os

from proxy_parser import normalize_proxy
from utils import (DEFAULT_CHECK_URL, ConfigurationError, SafeArgumentParser,
                   get_starship, run_cli, validate_check_url)


async def main():
    """Run only after explicit CLI invocation and valid configuration."""
    parser = SafeArgumentParser(description=__doc__)
    parser.add_argument("--proxy", default=os.environ.get("AIOPROXY_FORWARDED_PROXY"),
                        help="Forwarded proxy URL (default: AIOPROXY_FORWARDED_PROXY environment variable)")
    parser.add_argument("--requests", type=int, default=500)
    parser.add_argument("--check-url", default=DEFAULT_CHECK_URL)
    args = parser.parse_args()
    if not args.proxy or args.requests < 1:
        raise ConfigurationError("Configure a forwarded proxy and requests >= 1.")
    proxy = normalize_proxy(args.proxy)
    if not proxy:
        raise ConfigurationError("Expected a forwarded proxy endpoint.")
    validate_check_url(args.check_url)
    results = await asyncio.gather(*(
        get_starship(proxy, check_url=args.check_url) for _ in range(args.requests)
    ))
    oks = 0
    for result in results:
        ok = result["status"] and isinstance(result.get("message"), dict) and "ip" in result["message"]
        oks += bool(ok)
        print(f"{'OK' if ok else 'BAD'}: {result['proxy']}: {result['message']}")
    bads = len(results) - oks
    print(f"OKS: {oks}({round(oks / len(results) * 100)}%) / "
          f"BADS: {bads}({round(bads / len(results) * 100)}%)")


if __name__ == "__main__":
    raise SystemExit(run_cli(main))
