"""Installed CLI boundary; legacy options retain their existing semantics."""

import sys


def main():
    # Defer dependency imports and runtime setup until explicit invocation.
    if sys.argv[1:] == ["--version"]:
        from importlib.metadata import version

        print(version("aioproxy-check"))
        return 0
    from .legacy_check import main as check
    from .utils import run_cli

    return run_cli(check)
