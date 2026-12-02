"""Offline CLI boundaries, private transport identities and public artifacts."""

import asyncio
import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

import aiohttp

import aioproxy_check
import aioproxy_check_forwarded
import check_proxies
import utils


ROOT = Path(__file__).resolve().parents[1]
SECRET = "synthetic-password:/@%"
PROXY = f"http://demo:{quote(SECRET, safe='')}@proxy.example.com:8080"


@contextlib.contextmanager
def working_directory(path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


def close_cli_handlers():
    for handler in list(check_proxies.logger.handlers):
        if getattr(handler, "_proxy_checker_owned", False):
            check_proxies.logger.removeHandler(handler)
            handler.close()


class CliBoundaryTests(unittest.TestCase):
    def run_script(self, directory, script, *args):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        env.pop("AIOPROXY_FORWARDED_PROXY", None)
        # Direct script subprocesses fail immediately if a regression tries DNS
        # or a connection, even on paths expected to exit before measurements.
        guard = Path(directory) / "guard"
        guard.mkdir(exist_ok=True)
        (guard / "sitecustomize.py").write_text(
            "import socket\n"
            "def forbidden(*args, **kwargs):\n"
            "    raise AssertionError('network forbidden by offline test')\n"
            "socket.socket.connect = forbidden\n"
            "socket.getaddrinfo = forbidden\n", encoding="utf-8",
        )
        env["PYTHONPATH"] = os.pathsep.join((str(guard), str(ROOT)))
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / script), *args],
            cwd=directory, env=env, text=True, capture_output=True, timeout=15,
        )

    def test_imports_neither_run_checks_nor_touch_logging(self):
        for existing in (False, True):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as directory:
                log = Path(directory) / "actions.log"
                if existing:
                    log.write_bytes(b"preserve this log\n")
                code = (
                    "import asyncio, logging, socket\n"
                    "def forbidden(*a, **kw): raise AssertionError('import side effect')\n"
                    "asyncio.run = forbidden\n"
                    "logging.FileHandler = forbidden\n"
                    "socket.socket.connect = forbidden\n"
                    "import check_proxies, utils, aioproxy_check, aioproxy_check_forwarded\n"
                )
                result = subprocess.run(
                    [sys.executable, "-B", "-c", code], cwd=directory,
                    env=dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1"),
                    text=True, capture_output=True, timeout=15,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(log.exists(), existing)
                self.assertEqual(list(Path(directory).iterdir()), [log] if existing else [])
                if existing:
                    self.assertEqual(log.read_bytes(), b"preserve this log\n")

    def test_all_help_paths_leave_log_absent_or_unchanged(self):
        for script in ("check_proxies.py", "aioproxy_check.py", "aioproxy_check_forwarded.py"):
            for existing in (False, True):
                with self.subTest(script=script, existing=existing), tempfile.TemporaryDirectory() as directory:
                    log = Path(directory) / "actions.log"
                    if existing:
                        log.write_text("sentinel", encoding="utf-8")
                    result = self.run_script(directory, script, "--help")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("usage:", result.stdout)
                    self.assertEqual(log.exists(), existing)
                    if existing:
                        self.assertEqual(log.read_text(), "sentinel")

    def test_missing_empty_invalid_and_domain_input_fail_before_measurement(self):
        for script in ("check_proxies.py", "aioproxy_check.py"):
            cases = [
                (None, []), ("", []), ("# no proxies\n", []),
                (f"demo:{SECRET}@proxy.example.com:65536", []),
                (PROXY, ["--iterations", "0"]),
                (PROXY, ["--check-url", "ftp://example.com"]),
                (PROXY, ["--check-url", "https://example.com:0"]),
                (PROXY, ["--check-url", "https://bad host.example.com"]),
                (PROXY, ["--iterations", SECRET]),
            ]
            if script == "check_proxies.py":
                cases += [(PROXY, ["--max-concurrency", "0"]),
                          (PROXY, ["--retry-backoff", "nan"]),
                          (PROXY, ["--geo-rps", "inf"]),
                          (PROXY, ["--check-domains", "all"]),
                          (PROXY, ["--check-domains", "0"])]
            for content, args in cases:
                with self.subTest(script=script, args=args), tempfile.TemporaryDirectory() as directory:
                    (Path(directory) / "proxy").mkdir()
                    if content is not None:
                        (Path(directory) / "proxy" / "sample.txt").write_text(content)
                    result = self.run_script(directory, script, "sample.txt", *args)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertNotIn(SECRET, result.stdout + result.stderr)
                    self.assertNotIn(quote(SECRET, safe=""), result.stdout + result.stderr)
                    self.assertNotIn("FINAL", result.stdout + result.stderr)
                    self.assertFalse((Path(directory) / "actions.log").exists())
                    self.assertFalse((Path(directory) / "ok_proxies.txt").exists())

    def test_forwarded_default_and_invalid_arguments_fail_without_requests(self):
        for args in ([], ["--proxy", PROXY, "--requests", "0"], ["--requests", SECRET]):
            with self.subTest(args=args), tempfile.TemporaryDirectory() as directory:
                result = self.run_script(directory, "aioproxy_check_forwarded.py", *args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertNotIn(SECRET, result.stdout + result.stderr)

    def test_startup_failure_is_nonzero_and_has_no_exception_details(self):
        async def failure():
            raise OSError(PROXY)
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            self.assertEqual(utils.run_cli(failure), 1)
        self.assertEqual(output.getvalue(), "Run failed: OSError\n")

    def test_log_initialization_failure_has_no_completed_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "proxy").mkdir()
            (Path(directory) / "proxy" / "sample.txt").write_text(PROXY)
            (Path(directory) / "actions.log").mkdir()
            result = self.run_script(directory, "check_proxies.py", "sample.txt")
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertNotIn("FINAL", result.stdout + result.stderr)
            self.assertFalse((Path(directory) / "ok_proxies.txt").exists())


class FakeResponse:
    @property
    def content(self):
        return self

    async def iter_chunked(self, size):
        yield b'{"ip": "203.0.113.10"}'

    status = 200
    reason = PROXY  # A hostile service can reflect credentials in any text.

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    def raise_for_status(self):
        pass

    async def text(self):
        return '{"ip": "203.0.113.10"}'


class FakeSession:
    def __init__(self, *args, **kwargs):
        self.timeout = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def close(self):
        pass

    def get(self, **kwargs):
        return FakeResponse()


class RedactionTests(unittest.IsolatedAsyncioTestCase):
    def tearDown(self):
        close_cli_handlers()

    def assert_private(self, value):
        self.assertNotIn(SECRET, str(value))
        self.assertNotIn(quote(SECRET, safe=""), str(value))
        self.assertNotIn(PROXY, str(value))

    async def test_public_identity_keeps_auth_assignments_distinct(self):
        identity = utils.public_proxy(PROXY)
        self.assertEqual(identity, utils.public_proxy(PROXY))
        self.assertNotEqual(identity, utils.public_proxy(PROXY.replace("demo:", "other:")))
        self.assertIn("http://proxy.example.com:8080", identity)
        self.assert_private(identity)
        self.assertEqual(utils.public_url(f"https://demo:{quote(SECRET, safe='')}@example.com/private?token=secret"),
                         "https://example.com")

    async def test_transport_retains_auth_but_all_results_and_errors_are_public(self):
        session = FakeSession()
        with patch.object(session, "get", wraps=session.get) as get:
            result = await check_proxies.check_proxy(PROXY, "https://example.com", session, asyncio.Semaphore(1), 0, 0)
        self.assertEqual(get.call_args.kwargs["proxy"], PROXY)
        self.assertIsNotNone(get.call_args.kwargs["ssl"])
        self.assertTrue(result["status"])
        self.assert_private(json.dumps(result))
        for error in (aiohttp.InvalidURL(PROXY), aiohttp.ClientConnectionError(PROXY),
                      asyncio.TimeoutError(PROXY), OSError(PROXY)):
            with self.subTest(error=type(error).__name__), patch.object(session, "get", side_effect=error):
                result = await check_proxies.check_proxy(PROXY, "https://example.com", session, asyncio.Semaphore(1), 0, 0)
                with patch("aioproxycheck.transport.aiohttp.ClientSession", return_value=session):
                    domain = await check_proxies.check_domain_with_proxy(PROXY, "example.org", session, asyncio.Semaphore(1))
            self.assertFalse(result["status"])
            self.assert_private(json.dumps([result, domain]))

    async def test_legacy_utils_redact_success_and_external_error_text(self):
        for helper in (utils.get_starship, utils._get_starship):
            with patch("utils.aiohttp.ClientSession", FakeSession):
                result = await helper(PROXY)
            self.assertTrue(result["status"])
            self.assert_private(json.dumps(result))
            with patch("utils.aiohttp.ClientSession", FakeSession), patch.object(
                FakeSession, "get", side_effect=aiohttp.ClientConnectionError(PROXY)
            ):
                result = await helper(PROXY)
            self.assertFalse(result["status"])
            self.assertEqual(result["message"], "ClientConnectionError")
            self.assert_private(json.dumps(result))

    async def test_reflected_body_and_invalid_transport_configuration_are_safe(self):
        with patch.object(FakeResponse, "text", AsyncMock(return_value=PROXY)):
            result = await check_proxies.check_proxy(PROXY, "https://example.com", FakeSession(), asyncio.Semaphore(1), 0, 0)
            self.assertFalse(result["status"])
            self.assert_private(json.dumps(result))
        with patch.object(FakeSession, "get", side_effect=ValueError(PROXY)):
            with self.assertRaises(utils.ConfigurationError) as error:
                await check_proxies.check_proxy(PROXY, "https://example.com", FakeSession(), asyncio.Semaphore(1), 0, 0)
            self.assert_private(str(error.exception))

    async def test_normal_artifacts_and_logs_are_safe_and_export_is_explicit(self):
        for export_credentials in (False, True):
            with self.subTest(export=export_credentials), tempfile.TemporaryDirectory() as directory, working_directory(directory):
                Path("proxy").mkdir()
                Path("proxy/sample.txt").write_text(PROXY + "\nhttp://demo:synthetic-failure@proxy.example.com:8081")
                Path("domains.json").write_text('["example.org"]')
                args = ["check_proxies.py", "sample.txt", "--no-resolve-location", "--retries", "0", "--check-domains", "all"]
                if export_credentials:
                    args += ["--export-credentials", "private.txt"]
                original_get = FakeSession.get
                def get(session, **kwargs):
                    if ":8081" in kwargs.get("proxy", ""):
                        raise aiohttp.ClientConnectionError(kwargs["proxy"])
                    return original_get(session, **kwargs)
                with patch.object(sys, "argv", args), patch("check_proxies.aiohttp.ClientSession", FakeSession), \
                     patch.object(FakeSession, "get", get), contextlib.redirect_stderr(io.StringIO()):
                    await check_proxies.main()
                close_cli_handlers()
                for filename in ("actions.log", "ok_proxies.txt", "ok_proxies_with_ip.txt", "bad_proxies.txt", "domain_check_results.jsonl"):
                    content = Path(filename).read_text()
                    self.assert_private(content)
                    self.assertNotIn("synthetic-failure", content)
                domain = next(json.loads(line) for line in Path("domain_check_results.jsonl").read_text().splitlines()
                              if json.loads(line)["record_type"] == "domain_result")
                self.assertEqual(domain["message"], "HTTP 200")
                self.assertEqual(Path("private.txt").exists(), export_credentials)
                if export_credentials:
                    self.assertEqual(Path("private.txt").read_text(), PROXY)
                    self.assertEqual(stat.S_IMODE(Path("private.txt").stat().st_mode), 0o600)
                self.assertIn("FINAL SUMMARY", Path("actions.log").read_text())
                if export_credentials:
                    retry_args = args + ["--domain-results-file", "second-domain.jsonl"]
                    with patch.object(sys, "argv", retry_args), patch("check_proxies.aiohttp.ClientSession", FakeSession), \
                         patch.object(FakeSession, "get", get), contextlib.redirect_stderr(io.StringIO()):
                        with self.assertRaises(FileExistsError):
                            await check_proxies.main()
                    close_cli_handlers()
                    self.assertEqual(Path("private.txt").read_text(), PROXY)
                    self.assertNotIn("FINAL SUMMARY", Path("actions.log").read_text())

    async def test_legacy_entrypoints_print_only_public_results(self):
        for module, args in (
            (aioproxy_check, ["aioproxy_check.py", "sample.txt", "--no-resolve-location"]),
            (aioproxy_check_forwarded, ["aioproxy_check_forwarded.py", "--proxy", PROXY, "--requests", "1"]),
        ):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory, working_directory(directory):
                Path("proxy").mkdir()
                Path("proxy/sample.txt").write_text(PROXY)
                output = io.StringIO()
                with patch.object(sys, "argv", args), patch("utils.aiohttp.ClientSession", FakeSession), contextlib.redirect_stdout(output):
                    await module.main()
                self.assertIn("OK:", output.getvalue())
                self.assert_private(output.getvalue())


if __name__ == "__main__":
    unittest.main()
