"""Installed API/CLI boundaries and legacy module identity compatibility."""

import importlib
from importlib.metadata import version
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PackageTests(unittest.TestCase):
    def test_legacy_imports_share_one_implementation(self):
        for old, new in (("check_proxies", "legacy_check"), ("utils", "utils"),
                         ("proxy_parser", "proxy_parser"), ("aioproxy_check", "legacy_simple"),
                         ("aioproxy_check_forwarded", "legacy_forwarded")):
            self.assertIs(importlib.import_module(old), importlib.import_module("aioproxycheck." + new))

    def test_installed_version_comes_from_canonical_metadata(self):
        with (ROOT / "pyproject.toml").open("rb") as stream:
            canonical = tomllib.load(stream)["project"]["version"]
        self.assertEqual(version("aioproxy-check"), canonical)
        result = subprocess.run([str(Path(sys.executable).parent / "aioproxy"), "--version"],
                                text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), canonical)

    def test_package_imports_and_help_are_offline_and_leave_cwd_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory)
            guard = cwd / "guard"
            guard.mkdir()
            (guard / "sitecustomize.py").write_text(
                "import logging, socket\n"
                "def forbidden(*a, **kw): raise AssertionError('unexpected import or help side effect')\n"
                "socket.socket.connect = forbidden\n"
                "socket.getaddrinfo = forbidden\n"
                "logging.FileHandler = forbidden\n",
                encoding="utf-8",
            )
            env = dict(os.environ, PYTHONPATH=str(guard), PYTHONDONTWRITEBYTECODE="1")
            script = (
                "import asyncio, importlib, logging\n"
                "from sitecustomize import forbidden\n"
                "asyncio.run = forbidden\n"
                "before = tuple(logging.getLogger().handlers)\n"
                "for name in ['aioproxycheck', 'aioproxycheck.cli', 'aioproxycheck.contracts', "
                "'aioproxycheck.geo', 'aioproxycheck.analysis', 'aioproxycheck.reports', 'aioproxycheck.comparison', 'aioproxycheck.legacy_import', "
                "'aioproxycheck.proxy_parser', 'aioproxycheck.runner', 'aioproxycheck.history', 'aioproxycheck.transport', 'aioproxycheck.utils', 'aioproxycheck.legacy_check', "
                "'aioproxycheck.legacy_simple', 'aioproxycheck.legacy_forwarded', 'aioproxycheck.__main__']:\n"
                "    importlib.import_module(name)\n"
                "assert before == tuple(logging.getLogger().handlers)\n"
                "assert not logging.getLogger('ProxyChecker').handlers\n"
            )
            for existing in (False, True):
                log = cwd / "actions.log"
                if existing:
                    log.write_text("preserve this log\n", encoding="utf-8")
                before = {p.name: p.read_bytes() for p in cwd.iterdir() if p.is_file()}
                for command in ([sys.executable, "-B", "-c", script],
                                [str(Path(sys.executable).parent / "aioproxy"), "--help"],
                                [sys.executable, "-B", "-m", "aioproxycheck", "--help"],
                                [sys.executable, "-B", "-m", "aioproxycheck", "discover", "--help"],
                                [sys.executable, "-B", "-m", "aioproxycheck", "report", "--help"],
                                [sys.executable, "-B", "-m", "aioproxycheck", "compare", "--help"],
                                [sys.executable, "-B", "-m", "aioproxycheck", "import-curl", "--help"],
                                [sys.executable, "-B", "-m", "aioproxycheck", "enrich", "--help"]):
                    result = subprocess.run(command, cwd=cwd, env=env, text=True,
                                            capture_output=True, timeout=15)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(before, {p.name: p.read_bytes() for p in cwd.iterdir() if p.is_file()})

    def test_installed_console_retains_configuration_exit_code(self):
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            env.pop("PYTHONPATH", None)
            result = subprocess.run([str(Path(sys.executable).parent / "aioproxy"), "missing.txt"],
                                    cwd=directory, env=env, text=True, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 2)
            self.assertIn("Configuration error", result.stderr)
            self.assertFalse((Path(directory) / "actions.log").exists())
