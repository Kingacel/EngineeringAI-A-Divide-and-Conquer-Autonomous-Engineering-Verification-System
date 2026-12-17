#!/usr/bin/env bash
set -euo pipefail

# Bootstrap a fresh Debian/Ubuntu cloud VM (e.g., Google Cloud Compute Engine e2-standard-8)
# so all heavy Docker builds, `kit check`, and `eval/run.py` run in the cloud instead of on your laptop.

ENTRY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PARENT_DIR="$(dirname "$ENTRY_DIR")"
KIT_REPO="${PLE_KIT_REPO:-google-research/ple}"
KIT_DIR="${PLE_KIT_DIR:-$PARENT_DIR/ple}"

echo "[cloud-bootstrap] Installing system packages (docker, git, curl, tmux, python3)..."
if command -v apt-get >/dev/null 2>&1; then
  sudo apt-get update -y
  sudo apt-get install -y docker.io git curl tmux ca-certificates python3 python3-venv python3-pip
  sudo systemctl enable --now docker || true
  sudo usermod -aG docker "$USER" || true
fi

echo "[cloud-bootstrap] Installing uv..."
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
export PATH="$HOME/.local/bin:$PATH"

echo "[cloud-bootstrap] Installing Harbor 0.20.0..."
uv tool install harbor==0.20.0 --with websockets

echo "[cloud-bootstrap] Creating Python 3.12 test environment (.venv-cloud)..."
uv venv --python 3.12 "$ENTRY_DIR/.venv-cloud"
uv pip install --python "$ENTRY_DIR/.venv-cloud/bin/python" \
  -r "$ENTRY_DIR/requirements-ple.txt" \
  -r "$ENTRY_DIR/requirements-dev.txt"

echo "[cloud-bootstrap] Cloning competition kit into sibling directory: $KIT_DIR"
if [ ! -d "$KIT_DIR/.git" ]; then
  if [ -n "${PLE_KIT_TOKEN:-}" ]; then
    git clone "https://x-access-token:${PLE_KIT_TOKEN}@github.com/${KIT_REPO}.git" "$KIT_DIR" || true
  else
    git clone "https://github.com/${KIT_REPO}.git" "$KIT_DIR" || true
  fi
fi

echo ""
echo "[cloud-bootstrap] Setup complete."
echo "If you were just added to the 'docker' group, run: newgrp docker"
echo "Next, configure your cloud env (outside the repo) and run:"
echo "  bash scripts/cloud/run_cloud_ple.sh help"
