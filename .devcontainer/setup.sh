#!/usr/bin/env bash
set -euo pipefail

ENTRY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PARENT_DIR="$(dirname "$ENTRY_DIR")"
KIT_REPO="${PLE_KIT_REPO:-google-research/ple}"
KIT_DIR="${PLE_KIT_DIR:-$PARENT_DIR/ple}"

echo "[setup] Entry repo: $ENTRY_DIR"
echo "[setup] Installing uv..."
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
export PATH="$HOME/.local/bin:$PATH"

echo "[setup] Installing Harbor 0.20.0..."
uv tool install harbor==0.20.0 --with websockets || true

echo "[setup] Creating cloud test virtualenv (.venv-cloud)..."
uv venv --python 3.12 "$ENTRY_DIR/.venv-cloud"
uv pip install --python "$ENTRY_DIR/.venv-cloud/bin/python" \
  -r "$ENTRY_DIR/requirements-ple.txt" \
  -r "$ENTRY_DIR/requirements-dev.txt"

echo "[setup] Ensuring sibling competition kit at $KIT_DIR..."
if [ ! -d "$KIT_DIR/.git" ]; then
  if [ -n "${PLE_KIT_TOKEN:-}" ]; then
    git clone "https://x-access-token:${PLE_KIT_TOKEN}@github.com/${KIT_REPO}.git" "$KIT_DIR" || true
  else
    git clone "https://github.com/${KIT_REPO}.git" "$KIT_DIR" || true
  fi
fi

if [ ! -d "$KIT_DIR/.git" ]; then
  echo "[setup] NOTE: Could not clone https://github.com/${KIT_REPO}.git automatically."
  echo "[setup] If the kit repo is private, clone it beside this folder:"
  echo "        git clone https://github.com/${KIT_REPO}.git \"$KIT_DIR\""
fi

echo "[setup] Done. Use 'bash scripts/cloud/run_cloud_ple.sh help' to run tests/kit/eval in the cloud."
