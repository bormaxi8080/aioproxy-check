"""Installed CLI boundary; legacy options retain their existing semantics."""

import sys


def discovery_main(argv):
    import argparse
    import asyncio
    import json
    import signal
    from datetime import datetime, timezone
    from uuid import uuid4

    from .contracts import ContractError, RunConfig
    from .history import HistoryError, RunHistory, inspect_resume
    from .runner import DiscoverySettings, discover, preview
    from .sources import SourceError, add_source_arguments, load_cli_pool
    from .transport import Endpoint, TransportSettings

    class Parser(argparse.ArgumentParser):
        def error(self, message):
            # argparse's normal message includes rejected private input values.
            self.exit(2, "Configuration error: invalid discovery arguments.\n")

    parser = Parser(prog="aioproxy discover", description="Bounded egress sampling; no completeness claim.")
    add_source_arguments(parser)
    parser.add_argument("--proxy-type", choices=("http", "https", "socks4", "socks5", "socks5h"), default="http")
    parser.add_argument("--endpoint", action="append", required=True, help="Private HTTP(S) echo URL; repeat for multiple services")
    parser.add_argument("--endpoint-strategy", choices=("alternate", "verify"), default="alternate")
    parser.add_argument("--profile", choices=("repeat", "timed"), default="repeat")
    parser.add_argument("--rounds", type=int)
    parser.add_argument("--duration", type=float, help="Stop admitting requests after this many seconds")
    parser.add_argument("--interval", type=float, default=1)
    parser.add_argument("--full-sweep-interval", type=float, default=60)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--rps", type=float, default=10)
    parser.add_argument("--max-requests", type=int, required=True)
    parser.add_argument("--sentinel-count", type=int, default=0)
    parser.add_argument("--pilot-rounds", type=int, default=0)
    parser.add_argument("--rotation-behavior", choices=("unknown", "time", "connection", "session"), default="unknown")
    parser.add_argument("--expected-rotation", type=float)
    parser.add_argument("--session-label", help="Nonsecret label for caller-configured session behavior")
    parser.add_argument("--no-growth-sweeps", type=int)
    parser.add_argument("--min-duration", type=float, default=0)
    parser.add_argument("--min-full-windows", type=int, default=2)
    parser.add_argument("--connection-policy", choices=("fresh", "reuse"), default="fresh")
    parser.add_argument("--ip-family", choices=("auto", "ipv4", "ipv6"), default="auto")
    parser.add_argument("--retries", type=int, default=1)
    parser.add_argument("--retry-backoff", type=float, default=0.2)
    parser.add_argument("--connect-timeout", type=float, default=5)
    parser.add_argument("--read-timeout", type=float, default=5)
    parser.add_argument("--total-timeout", type=float, default=10)
    parser.add_argument("--max-response-bytes", type=int, default=65536)
    parser.add_argument("--history-root", default=".local/runs")
    parser.add_argument("--resume", help="Continue an inactive run directory with identical inputs/settings")
    parser.add_argument("--plan", action="store_true", help="Preview local inputs/settings with no requests or output files")
    args = parser.parse_args(argv)
    terminated = False

    async def run():
        def terminate():
            nonlocal terminated
            if not terminated:
                terminated = True
                task.cancel()
        task = asyncio.current_task()
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, terminate)
        # Source downloads are a separate explicit workflow. Discovery's budget
        # covers every request it can initiate; preview never downloads input.
        if args.allow_source_url:
            raise SourceError("Discovery requires local or stdin sources.")
        schedule = DiscoverySettings(
            profile=args.profile, rounds=(args.rounds if args.rounds is not None else
                                         1 if args.profile == "repeat" else None),
            duration_seconds=args.duration, interval_seconds=args.interval,
            full_sweep_interval_seconds=args.full_sweep_interval,
            concurrency=args.concurrency, rps=args.rps, max_requests=args.max_requests,
            sentinel_count=args.sentinel_count, pilot_rounds=args.pilot_rounds,
            rotation_behavior=args.rotation_behavior, expected_rotation_seconds=args.expected_rotation,
            session_label=args.session_label, no_growth_sweeps=args.no_growth_sweeps,
            min_duration_seconds=args.min_duration, min_full_windows=args.min_full_windows)
        settings = TransportSettings(
            connection_policy=args.connection_policy, ip_family=args.ip_family,
            retries=args.retries, retry_backoff=args.retry_backoff,
            connect_timeout=args.connect_timeout, read_timeout=args.read_timeout,
            total_timeout=args.total_timeout, max_response_bytes=args.max_response_bytes)
        endpoints = tuple(Endpoint(url) for url in args.endpoint)
        loaded = await load_cli_pool(args)
        plan = preview(loaded, schedule, settings, endpoints, args.endpoint_strategy)
        if args.resume:
            state = inspect_resume(args.resume, loaded.snapshot, schedule, settings,
                                   endpoints, args.endpoint_strategy)
            plan["resume"] = state.to_dict()
            plan["remaining_requests"] = max(0, schedule.max_requests - state.spent_requests)
            plan["remaining_duration_seconds"] = (max(0, schedule.duration_seconds - (
                datetime.now(timezone.utc) - state.origin_started_at).total_seconds())
                if schedule.duration_seconds is not None else None)
        if args.plan or args.inspect_input:
            print(json.dumps(plan, sort_keys=True))
            return 0
        config = RunConfig(run_id="run-" + uuid4().hex,
                           proxy_ids=tuple(p.proxy_id for p in loaded.snapshot.proxies),
                           endpoints=tuple(e.origin for e in endpoints),
                           concurrency=schedule.concurrency, max_requests=schedule.max_requests)
        if args.resume:
            owner = await RunHistory.resume_from(args.resume, args.history_root, config, loaded.snapshot,
                                                settings=settings, endpoints=endpoints,
                                                endpoint_strategy=args.endpoint_strategy, discovery=schedule)
        else:
            owner = await RunHistory.create(args.history_root, config, loaded.snapshot,
                                           settings=settings, endpoints=endpoints,
                                           endpoint_strategy=args.endpoint_strategy,
                                           discovery=schedule)
        async with owner as history:
            result = await discover(loaded, schedule, settings, endpoints, history,
                                    strategy=args.endpoint_strategy)
            rebuilt = await history.close(stop_reason=result["stop_reason"])
        print(json.dumps(dict(run_id=config.run_id, discovery=result,
                              summary=rebuilt.summary.to_dict()), sort_keys=True))
        return 0

    try:
        return asyncio.run(run())
    except HistoryError:
        print("Discovery history failed; the run is not confirmed complete.", file=sys.stderr)
        return 1
    except (ContractError, SourceError, ValueError):
        print("Configuration error: invalid discovery configuration or input.", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Discovery interrupted.", file=sys.stderr)
        return 130
    except asyncio.CancelledError:
        print("Discovery interrupted.", file=sys.stderr)
        return 143 if terminated else 130
    except Exception:
        print("Discovery execution failed; inspect private run history.", file=sys.stderr)
        return 1


def main():
    # Defer dependency imports and runtime setup until explicit invocation.
    if sys.argv[1:] == ["--version"]:
        from importlib.metadata import version

        print(version("aioproxy-check"))
        return 0
    if sys.argv[1:2] == ["discover"]:
        return discovery_main(sys.argv[2:])
    if sys.argv[1:2] == ["report"]:
        from .reports import main as report

        return report(sys.argv[2:])
    if sys.argv[1:2] == ["compare"]:
        from .comparison import main as compare

        return compare(sys.argv[2:])
    if sys.argv[1:2] == ["enrich"]:
        from .geo import main as enrich

        return enrich(sys.argv[2:])
    if sys.argv[1:2] == ["import-curl"]:
        from .legacy_import import main as import_curl

        return import_curl(sys.argv[2:])
    from .legacy_check import main as check
    from .utils import run_cli

    return run_cli(check)
