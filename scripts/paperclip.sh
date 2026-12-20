#!/bin/sh
# Run as the Paperclip worker. Keep tools and packages outside the checkout.
set -eu
cd "$(dirname "$0")/.."
tools=${AIO_TOOLS:-/paperclip/instances/default/tools/aioproxy-check}
export UV_CACHE_DIR="$tools/cache" UV_PROJECT_ENVIRONMENT="$tools/venv"
export PYTHONDONTWRITEBYTECODE=1 UV_NO_PYTHON_DOWNLOADS=1
bin=$UV_PROJECT_ENVIRONMENT/bin
case "${1:-}" in
  setup)
    # Single writer, trusted checkout only. Reinstall even for same-version patches.
    "$tools/uv" sync --locked --no-editable --reinstall-package aioproxy-check --python /usr/bin/python3
    "$tools/uv" pip check --python "$bin/python"
    "$bin/aioproxy" --version
    "$bin/aioproxy" discover --help >/dev/null
    ;;
  smoke|test)
    # The installed CLI and current source must both work.
    "$bin/aioproxy" --version
    "$bin/aioproxy" discover --help >/dev/null
    PYTHONPATH=src "$bin/python" -B -m aioproxycheck discover --help >/dev/null
    if [ "$1" = test ]; then
      exec "$bin/python" -B scripts/offline_suite.py
    fi
    PYTHONPATH="$PWD/scripts/offline_guard" exec "$bin/python" -B -m unittest discover -s tests -p test_offline_acceptance.py
    ;;
  *) echo "usage: $0 setup|smoke|test" >&2; exit 2 ;;
esac
