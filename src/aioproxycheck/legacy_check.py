"""Asynchronously check proxy lists and record results."""

import argparse
import asyncio
import ipaddress
import json
import logging
import math
import os
import ssl
from datetime import datetime
from pathlib import Path

import aiohttp
from colorama import Fore, Style, init as colorama_init
from tqdm import tqdm

from .geo import GeoCache, GeoEnricher, GeoSettings
from .proxy_parser import load_domains, normalize_proxy, select_domains
from .sources import add_source_arguments, load_cli_pool
from .utils import (ConfigurationError, SafeArgumentParser, format_error, get_ssl_context,
                   public_proxy, public_url, run_cli, validate_check_url)

try:
    from aiohttp_socks import ProxyConnector
    from python_socks import ProxyError as SocksProxyError
except ImportError:
    ProxyConnector = None

    class SocksProxyError(Exception):
        """Fallback SOCKS exception type when optional deps are missing."""

# ------------------- CONFIGURATION -------------------
PROXY_DIR = Path("proxy")                       # Folder with proxy lists
PROXY_TYPES = ("http", "socks4", "socks5")
CHECK_SERVICE_URL = "https://api.myip.com"
GEO_CACHE_FILE = "geo_ip_cache.json"
OK_PROXIES_WITH_IP_FILE = "ok_proxies_with_ip.txt"  # Working proxies with all observed IPs
OK_PROXIES_FILE = "ok_proxies.txt"             # Working proxies only (no IPs)
BAD_PROXIES_FILE = "bad_proxies.txt"           # Proxies that never returned IP
DOMAIN_RESULTS_FILE = "domain_check_results.jsonl"
LOG_FILE = "actions.log"                       # Log file name
TIMEOUT = 5                                    # Request timeout in seconds
MAX_CONCURRENCY = 200                          # Max simultaneous proxy checks
RETRIES = 1                                    # Additional retries per proxy check
RETRY_BACKOFF = 0.2                            # Base retry delay in seconds
GEO_MAX_CONCURRENCY = 20                       # Max simultaneous geolocation lookups
GEO_RETRIES = 3                                # Additional retries for geolocation lookups
GEO_RETRY_BACKOFF = 1.0                        # Base geolocation retry delay in seconds
GEO_RPS = 5.0                                  # Rate limit for geolocation requests per second
# ------------------------------------------------------

logger = logging.getLogger("ProxyChecker")


class ColorFormatter(logging.Formatter):
    """Custom formatter to add colors to console log levels."""
    COLORS = {
        logging.DEBUG: Style.DIM,
        logging.INFO: Fore.CYAN,
        logging.WARNING: Fore.YELLOW,
        logging.ERROR: Fore.RED,
        logging.CRITICAL: Fore.RED + Style.BRIGHT,
    }

    def format(self, record):
        color = self.COLORS.get(record.levelno, "")
        return f"{color}{super().format(record)}{Style.RESET_ALL}"


def configure_logging():
    """Own and close only this CLI's handlers at the explicit run boundary."""
    colorama_init(autoreset=True)
    for handler in list(logger.handlers):
        if getattr(handler, "_proxy_checker_owned", False):
            logger.removeHandler(handler)
            handler.close()
    file_handler = logging.FileHandler(LOG_FILE, mode="w", encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    ))
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(ColorFormatter("%(message)s"))
    for handler in (file_handler, console_handler):
        handler._proxy_checker_owned = True
        logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False


def parse_args():
    """Parse CLI args."""
    parser = SafeArgumentParser(
        description="Asynchronously check proxy inputs from files, stdin or configured sources.",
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
        help="Resolve country code for each proxy IP and write it to output (default: true)",
    )
    parser.add_argument(
        "--check-url",
        default=CHECK_SERVICE_URL,
        help=(
            "URL used to detect proxy egress IP "
            "(default: https://api.myip.com)"
        ),
    )
    parser.add_argument(
        "--max-concurrency",
        type=int,
        default=MAX_CONCURRENCY,
        help="Maximum simultaneous proxy checks (default: 200)",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=RETRIES,
        help="Additional retries per proxy on transient errors (default: 1)",
    )
    parser.add_argument(
        "--retry-backoff",
        type=float,
        default=RETRY_BACKOFF,
        help="Base retry delay in seconds (default: 0.2)",
    )
    parser.add_argument(
        "--geo-max-concurrency",
        type=int,
        default=GEO_MAX_CONCURRENCY,
        help="Maximum simultaneous geolocation lookups (default: 20)",
    )
    parser.add_argument(
        "--geo-retries",
        type=int,
        default=GEO_RETRIES,
        help="Additional retries for geolocation lookup errors (default: 3)",
    )
    parser.add_argument(
        "--geo-retry-backoff",
        type=float,
        default=GEO_RETRY_BACKOFF,
        help="Base geolocation retry delay in seconds (default: 1.0)",
    )
    parser.add_argument(
        "--geo-rps",
        type=float,
        default=GEO_RPS,
        help="Max geolocation requests per second, 0 disables throttling (default: 5.0)",
    )
    parser.add_argument(
        "--geo-cache-file",
        default=GEO_CACHE_FILE,
        help="Path to local geolocation cache file (default: geo_ip_cache.json)",
    )
    parser.add_argument("--geo-cache-ttl", type=float, default=30 * 86400,
                        help="Positive cache TTL in seconds; legacy ages require refresh (default: 2592000)")
    parser.add_argument("--geo-negative-ttl", type=float, default=60,
                        help="Transient negative cache TTL in seconds; 0 disables (default: 60)")
    parser.add_argument(
        "--check-domains",
        metavar="N|all",
        help=(
            "Run extra checks for working proxies against N random domains or all domains "
            "from domains.json"
        ),
    )
    parser.add_argument(
        "--domains-file",
        default="domains.json",
        help="Path to domains JSON file for --check-domains (default: domains.json)",
    )
    parser.add_argument(
        "--domain-results-file",
        default=DOMAIN_RESULTS_FILE,
        help=(
            "File for domain check results in JSON Lines format "
            f"(default: {DOMAIN_RESULTS_FILE})"
        ),
    )
    parser.add_argument(
        "--export-credentials", metavar="PATH",
        help="Explicitly export reusable working proxy URLs with credentials (private file, mode 600)",
    )
    return parser.parse_args()


def extract_ip_from_response(response_body: str):
    """
    Extract an IP address from response text.

    Supported response formats:
      - JSON object with key "ip" / "origin" / "query"
      - JSON string with raw IP
      - Plain text IP
    """
    stripped = response_body.strip()
    if not stripped:
        return None

    parsed = stripped
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        parsed = stripped

    candidates = []
    if isinstance(parsed, dict):
        for key in ("ip", "origin", "query"):
            value = parsed.get(key)
            if isinstance(value, str):
                candidates.append(value)
    elif isinstance(parsed, str):
        candidates.append(parsed)

    for candidate in candidates:
        # "origin" may contain a comma-separated IP list.
        first_part = candidate.split(",")[0].strip()
        try:
            ipaddress.ip_address(first_part)
            return first_part
        except ValueError:
            continue
    return None


async def check_proxy(
    proxy: str,
    check_url: str,
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    retries: int,
    retry_backoff: float,
):
    """Try connecting to the check URL through the provided proxy."""
    identity = public_proxy(proxy)
    proxy_scheme = proxy.split("://", 1)[0].lower() if "://" in proxy else "http"
    is_socks_proxy = proxy_scheme in {"socks4", "socks5"}

    for attempt in range(retries + 1):
        try:
            async with semaphore:
                if is_socks_proxy:
                    if ProxyConnector is None:
                        return {
                            "status": False,
                            "message": (
                                "SOCKS proxy support requires aiohttp-socks package. "
                                "Install dependencies from requirements.txt"
                            ),
                            "proxy": identity,
                        }

                    connector = ProxyConnector.from_url(proxy)
                    async with aiohttp.ClientSession(
                        connector=connector,
                        timeout=session.timeout,
                    ) as socks_session:
                        async with socks_session.get(
                            url=check_url,
                            ssl=get_ssl_context(),
                        ) as response:
                            response.raise_for_status()
                            body = await response.text()
                else:
                    async with session.get(
                        url=check_url,
                        proxy=proxy,
                        ssl=get_ssl_context(),
                    ) as response:
                        response.raise_for_status()
                        body = await response.text()
            ip = extract_ip_from_response(body)
            if ip is None:
                return {
                    "status": False,
                    "message": "IP not found in check response",
                    "proxy": identity,
                }
            return {"status": True, "message": {"ip": ip}, "proxy": identity}
        except aiohttp.InvalidURL:
            return {"status": False, "message": "Invalid proxy URL", "proxy": identity}
        except ValueError:
            raise ConfigurationError("Invalid proxy or target configuration.") from None
        except (
            aiohttp.ClientError,
            asyncio.TimeoutError,
            ssl.SSLError,
            SocksProxyError,
            OSError,
        ) as error:
            if attempt < retries:
                await asyncio.sleep(retry_backoff * (attempt + 1))
                continue
            return {"status": False, "message": format_error(error), "proxy": identity}


async def check_domain_with_proxy(
    proxy: str,
    domain: str,
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
):
    """Check whether a domain opens through a working proxy."""
    identity = public_proxy(proxy)
    proxy_scheme = proxy.split("://", 1)[0].lower() if "://" in proxy else "http"
    is_socks_proxy = proxy_scheme in {"socks4", "socks5"}
    urls = [f"https://{domain}", f"http://{domain}"]

    async with semaphore:
        for url in urls:
            try:
                if is_socks_proxy:
                    if ProxyConnector is None:
                        return {
                            "status": False,
                            "proxy": identity,
                            "domain": public_url(f"https://{domain}").removeprefix("https://"),
                            "url": public_url(url),
                            "status_code": None,
                            "message": (
                                "SOCKS proxy support requires aiohttp-socks package. "
                                "Install dependencies from requirements.txt"
                            ),
                        }
                    connector = ProxyConnector.from_url(proxy)
                    async with aiohttp.ClientSession(
                        connector=connector,
                        timeout=session.timeout,
                    ) as socks_session:
                        async with socks_session.get(url=url, ssl=get_ssl_context()) as response:
                            return {
                                "status": response.status < 500,
                                "proxy": identity,
                                "domain": public_url(f"https://{domain}").removeprefix("https://"),
                                "url": public_url(url),
                                "status_code": response.status,
                                "message": f"HTTP {response.status}",
                            }
                async with session.get(url=url, proxy=proxy, ssl=get_ssl_context()) as response:
                    return {
                        "status": response.status < 500,
                        "proxy": identity,
                        "domain": public_url(f"https://{domain}").removeprefix("https://"),
                        "url": public_url(url),
                        "status_code": response.status,
                        "message": f"HTTP {response.status}",
                    }
            except (
                aiohttp.ClientError,
                asyncio.TimeoutError,
                ssl.SSLError,
                SocksProxyError,
                OSError,
            ) as error:
                last_error = error
            except ValueError:
                raise ConfigurationError("Invalid proxy or target configuration.") from None

        return {
            "status": False,
            "proxy": identity,
            "domain": public_url(f"https://{domain}").removeprefix("https://"),
            "url": public_url(urls[-1]),
            "status_code": None,
            "message": format_error(last_error),
        }


async def run_domain_checks(proxies, domains, max_concurrency: int, output_file: Path):
    """Run domain checks for working proxies and save JSON Lines results."""
    if not proxies or not domains:
        return []

    results = []
    semaphore = asyncio.Semaphore(max_concurrency)
    connector = aiohttp.TCPConnector(
        limit=max_concurrency,
        limit_per_host=max_concurrency,
    )
    client_timeout = aiohttp.ClientTimeout(total=TIMEOUT)

    async with aiohttp.ClientSession(connector=connector, timeout=client_timeout) as session:
        checks = [(proxy, domain) for proxy in proxies for domain in domains]
        batch_size = max(max_concurrency * 10, max_concurrency)
        with tqdm(total=len(checks), desc="Domain checks") as progress:
            for start in range(0, len(checks), batch_size):
                batch = checks[start:start + batch_size]
                tasks = [
                    asyncio.create_task(check_domain_with_proxy(proxy, domain, session, semaphore))
                    for proxy, domain in batch
                ]
                for task in asyncio.as_completed(tasks):
                    result = await task
                    results.append(result)
                    progress.update(1)

    with open(output_file, "w", encoding="utf-8") as file_obj:
        for result in results:
            file_obj.write(json.dumps(result, ensure_ascii=False, sort_keys=True))
            file_obj.write("\n")

    return results


async def run_iteration(
    proxy_list,
    iteration_num,
    all_ok_proxies,
    bad_proxy_stats,
    check_url,
    max_concurrency,
    retries,
    retry_backoff,
    resolve_location,
):
    """
    Run a single iteration of proxy checks.
    Side effects:
      - Updates all_ok_proxies: dict {proxy: {ip1: country1, ip2: country2}}
      - Updates bad_proxy_stats: dict {
          proxy: {"fail_count": int, "last_error": str, "last_check": str}
        }
    """
    oks = 0
    bads = 0
    results = []
    semaphore = asyncio.Semaphore(max_concurrency)
    connector = aiohttp.TCPConnector(
        limit=max_concurrency,
        limit_per_host=max_concurrency,
    )
    client_timeout = aiohttp.ClientTimeout(total=TIMEOUT)

    async with aiohttp.ClientSession(connector=connector, timeout=client_timeout) as session:
        # Keep a bounded number of in-memory tasks while still streaming progress.
        batch_size = max(max_concurrency * 10, max_concurrency)
        with tqdm(total=len(proxy_list), desc=f"Iteration {iteration_num}") as progress:
            for start in range(0, len(proxy_list), batch_size):
                batch = proxy_list[start:start + batch_size]
                tasks = [
                    asyncio.create_task(
                        check_proxy(
                            proxy,
                            check_url,
                            session,
                            semaphore,
                            retries,
                            retry_backoff,
                        )
                    )
                    for proxy in batch
                ]
                for task in asyncio.as_completed(tasks):
                    result = await task
                    results.append(result)
                    progress.update(1)

    for result in results:
        proxy = result["proxy"]
        if result["status"] and isinstance(result["message"], dict) and "ip" in result["message"]:
            ip = result["message"]["ip"]
            country_code = "N/A" if resolve_location else ""
            logger.info("OK: %s -> IP: %s", proxy, ip)
            oks += 1
            # Store all observed IPs with country code (if enabled)
            if proxy not in all_ok_proxies:
                all_ok_proxies[proxy] = {}
            if ip not in all_ok_proxies[proxy]:
                all_ok_proxies[proxy][ip] = country_code
        else:
            err = result["message"]
            logger.warning("BAD: %s -> %s", proxy, err)
            bads += 1
            if proxy not in bad_proxy_stats:
                bad_proxy_stats[proxy] = {"fail_count": 0, "last_error": "", "last_check": ""}
            bad_proxy_stats[proxy]["fail_count"] += 1
            bad_proxy_stats[proxy]["last_error"] = str(err)
            bad_proxy_stats[proxy]["last_check"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    oks_percent = round(oks / len(proxy_list) * 100)
    bads_percent = round(bads / len(proxy_list) * 100)
    logger.info(
        "Iteration %s summary: OK: %s (%s%%) / BAD: %s (%s%%)",
        iteration_num,
        oks,
        oks_percent,
        bads,
        bads_percent,
    )
    return oks, bads


async def main():
    """Load proxies, run checks, and write summary output files."""
    args = parse_args()
    for name, minimum in (
        ("iterations", 1), ("max_concurrency", 1), ("retries", 0),
        ("retry_backoff", 0), ("geo_max_concurrency", 1), ("geo_retries", 0),
        ("geo_retry_backoff", 0), ("geo_rps", 0),
        ("geo_cache_ttl", 0), ("geo_negative_ttl", 0),
    ):
        value = getattr(args, name)
        if (isinstance(value, float) and not math.isfinite(value)) or value < minimum:
            raise ConfigurationError(f"{name.replace('_', '-')} must be finite and >= {minimum}.")
    validate_check_url(args.check_url)
    output_paths = [LOG_FILE, OK_PROXIES_FILE, OK_PROXIES_WITH_IP_FILE, BAD_PROXIES_FILE]
    if args.check_domains is not None:
        output_paths.append(args.domain_results_file)
    if args.resolve_location:
        output_paths.append(args.geo_cache_file)
    if args.export_credentials:
        output_paths.append(args.export_credentials)
    pool = await load_cli_pool(args, legacy_directory=PROXY_DIR, output_paths=output_paths)
    if args.inspect_input:
        print(pool.snapshot.to_json())
        return
    proxy_list = list(pool.routing_urls)
    skipped_lines = pool.snapshot.skipped_count
    if ProxyConnector is None and any(proxy.startswith("socks") for proxy in proxy_list):
        raise ConfigurationError("SOCKS proxy support requires aiohttp-socks.")
    selected_domains = []
    if args.check_domains is not None:
        try:
            domains = load_domains(Path(args.domains_file))
            selected_domains = select_domains(domains, args.check_domains)
        except (OSError, UnicodeError, ValueError):
            raise ConfigurationError("Cannot load domains; use a readable nonempty JSON list and a positive count or 'all'.") from None
        if not selected_domains:
            raise ConfigurationError("Domain list is empty.")
    transport_by_identity = {public_proxy(proxy): proxy for proxy in proxy_list}
    configure_logging()
    get_ssl_context()

    logger.info(
        "Loaded %s proxies from pool %s (default_type_for_scheme_less=%s)",
        len(proxy_list),
        pool.snapshot.pool_id,
        args.proxy_type,
    )
    logger.info("Check URL: %s", public_url(args.check_url))
    logger.info(
        "Concurrency=%s, retries=%s, retry_backoff=%ss",
        args.max_concurrency,
        args.retries,
        args.retry_backoff,
    )
    logger.info(
        "Geo settings: concurrency=%s, retries=%s, retry_backoff=%ss, rps=%s, cache=%s",
        args.geo_max_concurrency,
        args.geo_retries,
        args.geo_retry_backoff,
        args.geo_rps,
        args.geo_cache_file,
    )
    if skipped_lines:
        logger.info("Skipped %s non-proxy lines (headers/comments/empty).", skipped_lines)
    if pool.snapshot.duplicate_count:
        logger.info("Retained %s duplicate proxy entries.", pool.snapshot.duplicate_count)

    total_oks = 0
    total_bads = 0
    all_ok_proxies = {}   # {proxy: {ip1: country1, ip2: country2}}
    bad_proxy_stats = {}  # {proxy: {"fail_count": int, "last_error": str, "last_check": str}}
    geo_cache_file = Path(args.geo_cache_file)

    # Multiple iterations
    for i in range(1, args.iterations + 1):
        oks, bads = await run_iteration(
            proxy_list,
            i,
            all_ok_proxies,
            bad_proxy_stats,
            args.check_url,
            args.max_concurrency,
            args.retries,
            args.retry_backoff,
            args.resolve_location,
        )
        total_oks += oks
        total_bads += bads

    # Enrichment starts only after every proxy iteration has finished. Its
    # failures and latency cannot change proxy success or sampling cadence.
    if args.resolve_location:
        cache = GeoCache.load(geo_cache_file)
        settings = GeoSettings(concurrency=args.geo_max_concurrency, rps=args.geo_rps,
                               retries=args.geo_retries, retry_backoff=args.geo_retry_backoff,
                               ttl_seconds=args.geo_cache_ttl,
                               negative_ttl_seconds=args.geo_negative_ttl)
        async with GeoEnricher(cache, settings) as geo:
            countries = await geo.enrich(ip for ips in all_ok_proxies.values() for ip in ips)
            for ips in all_ok_proxies.values():
                for ip in ips:
                    ips[ip] = countries.get(ip, "N/A")
            logger.info("Geo enrichment: lookup_failures=%s, cache_issues=%s, cache_write_failures=%s",
                        geo.errors, len(cache.issues), geo.cache_write_failures)

    # ---- Write GOOD proxies to two files ----
    # 1) Proxies WITH all observed IPs
    if args.resolve_location:
        ok_with_ip_lines = [
            "{} -> {}".format(
                proxy,
                ", ".join(
                    f"{ip} ({country})" for ip, country in sorted(all_ok_proxies[proxy].items())
                ),
            )
            for proxy in sorted(all_ok_proxies.keys())
        ]
    else:
        ok_with_ip_lines = [
            f"{proxy} -> {sorted(all_ok_proxies[proxy].keys())}"
            for proxy in sorted(all_ok_proxies.keys())
        ]
    Path(OK_PROXIES_WITH_IP_FILE).write_text("\n".join(ok_with_ip_lines), encoding="utf-8")

    # 2) Proxies ONLY (no IPs)
    Path(OK_PROXIES_FILE).write_text(
        "\n".join(proxy for proxy in sorted(all_ok_proxies.keys())),
        encoding="utf-8",
    )

    if args.export_credentials:
        # Exclusive creation prevents overwriting unrelated or public files.
        fd = os.open(args.export_credentials, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as export:
            export.write("\n".join(transport_by_identity[key] for key in sorted(all_ok_proxies)))

    domain_results = []
    if args.check_domains:
        if selected_domains and all_ok_proxies:
            logger.info("%s", "=" * 50)
            logger.info(
                "DOMAIN CHECKS: %s working proxies x %s domains",
                len(all_ok_proxies),
                len(selected_domains),
            )
            domain_results = await run_domain_checks(
                [transport_by_identity[key] for key in sorted(all_ok_proxies)],
                selected_domains,
                args.max_concurrency,
                Path(args.domain_results_file),
            )
            domain_ok = sum(1 for result in domain_results if result["status"])
            domain_bad = len(domain_results) - domain_ok
            logger.info("Domain OK: %s / BAD: %s", domain_ok, domain_bad)
            logger.info("Domain check results saved to %s", args.domain_results_file)
        elif args.check_domains:
            Path(args.domain_results_file).write_text("", encoding="utf-8")
            logger.info(
                "Domain checks skipped: %s working proxies, %s selected domains.",
                len(all_ok_proxies),
                len(selected_domains),
            )

    # ---- Write NEVER-SUCCESSFUL proxies (sorted by fails desc) ----
    never_ok = {
        proxy: stats
        for proxy, stats in bad_proxy_stats.items()
        if proxy not in all_ok_proxies
    }
    with open(BAD_PROXIES_FILE, "w", encoding="utf-8") as f:
        for proxy, stats in sorted(
            never_ok.items(),
            key=lambda x: x[1]["fail_count"],
            reverse=True,
        ):
            f.write(
                f"{proxy} | Fails: {stats['fail_count']} | "
                f"Last error: {stats['last_error']} | Last check: {stats['last_check']}\n"
            )

    # Final summary
    total_checks = total_oks + total_bads
    success_rate = round(total_oks / total_checks * 100) if total_checks else 0

    logger.info("%s", "=" * 50)
    logger.info("FINAL SUMMARY for %s iterations:", args.iterations)
    logger.info("Total checks: %s", total_checks)
    logger.info("Total OK: %s", total_oks)
    logger.info("Total BAD: %s", total_bads)
    logger.info("Success rate: %s%%", success_rate)
    logger.info("Working proxies with IPs saved to %s", OK_PROXIES_WITH_IP_FILE)
    logger.info("Working proxies only saved to %s", OK_PROXIES_FILE)
    logger.info("Never-successful proxies saved to %s", BAD_PROXIES_FILE)
    logger.info("%s", "=" * 50)
