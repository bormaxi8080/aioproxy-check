"""Compatibility wrapper; implementation lives in aioproxycheck."""

import sys
from pathlib import Path

# Keep direct source-checkout invocation working before an editable install.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from aioproxycheck import legacy_forwarded as _implementation

if __name__ == "__main__":
    raise SystemExit(_implementation.run_cli(_implementation.main))
else:
    sys.modules[__name__] = _implementation
