"""Allow python -m aioproxycheck with the installed CLI contract."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
