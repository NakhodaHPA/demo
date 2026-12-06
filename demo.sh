#!/bin/sh
# Starts the Nakhoda demo. Without Python 3.12 or later, it offers to install one into
# .demo with uv, so the system Python stays as it is.
set -eu
cd "$(dirname "$0")"

# Python 3.12 or later with venv. Debian and Ubuntu ship venv separately.
recent() {
  "$1" -c 'import sys, venv, ensurepip; raise SystemExit(sys.version_info < (3, 12))' 2>/dev/null
}

PYTHON=""
for candidate in python3 python3.14 python3.13 python3.12; do
  if command -v "$candidate" >/dev/null 2>&1 && recent "$candidate"; then
    PYTHON=$candidate
    break
  fi
done

UV="$PWD/.demo/uv/uv"
export UV_PYTHON_INSTALL_DIR="$PWD/.demo/python" UV_CACHE_DIR="$PWD/.demo/uv-cache"
if [ -z "$PYTHON" ] && [ -x "$UV" ]; then
  PYTHON=$(UV_PYTHON_PREFERENCE=only-managed "$UV" python find '>=3.12' 2>/dev/null || true)
fi

if [ -z "$PYTHON" ]; then
  printf "The demo needs Python 3.12 or later. Install it into this folder with uv? [Y/n] "
  if ! read -r answer; then answer=n; fi
  case "$answer" in
    ""|y|Y|yes) ;;
    *) echo "Install Python 3.12 or later and run ./demo.sh again."; exit 1 ;;
  esac
  mkdir -p .demo
  if command -v curl >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | env UV_UNMANAGED_INSTALL="$PWD/.demo/uv" sh || true
  elif command -v wget >/dev/null 2>&1; then
    wget -qO- https://astral.sh/uv/install.sh | env UV_UNMANAGED_INSTALL="$PWD/.demo/uv" sh || true
  fi
  if [ ! -x "$UV" ]; then
    echo "We could not install uv. Check the internet connection, or install Python 3.12 or later and run ./demo.sh again."
    exit 1
  fi
  "$UV" python install --no-bin 3.12
  PYTHON=$(UV_PYTHON_PREFERENCE=only-managed "$UV" python find '>=3.12')
fi

exec "$PYTHON" launch.py "$@"
