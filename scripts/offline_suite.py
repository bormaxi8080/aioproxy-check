"""Run the complete suite with loopback-only sockets, including subprocesses."""

import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def main():
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=str(ROOT / "scripts" / "offline_guard"))
    return subprocess.call([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"],
                           cwd=ROOT, env=env)


if __name__ == "__main__":
    raise SystemExit(main())
