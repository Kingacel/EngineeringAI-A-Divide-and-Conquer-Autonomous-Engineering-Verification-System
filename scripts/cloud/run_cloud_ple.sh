#!/usr/bin/env bash
set -euo pipefail

# Cloud execution helper for EngineeringAI PLE harness.
# Designed to run inside GitHub Codespaces or a cloud VM (GCE/AWS/Azure) so your laptop does zero heavy work.

ENTRY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PARENT_DIR="$(dirname "$ENTRY_DIR")"
KIT_DIR="${PLE_KIT_DIR:-$PARENT_DIR/ple}"
ENV_DIR="$HOME/.config/ple"
ENV_FILE="$ENV_DIR/local.env"
LOG_DIR="$HOME/.cache/ple-cloud"

export PATH="$HOME/.local/bin:$PATH"
mkdir -p "$ENV_DIR" "$LOG_DIR"
chmod 700 "$ENV_DIR"

usage() {
  cat <<'EOF'
Usage: bash scripts/cloud/run_cloud_ple.sh <command> [args]

Commands:
  tests              Run the offline unit test suite + check_requirements.py in .venv-cloud
  proxy              Start the local Vertex AI model proxy in the background (needs VERTEXAI_PROJECT)
  check [--rebuild]  Run `uv run python -m kit check <entry> --cancel-test`
  eval [task_id]     Run `uv run python eval/run.py <entry>` (or `--tasks <task_id>`)
  eval-bg [task_id]  Run `eval` detached via nohup so closing your laptop will not stop it
  artifacts          Validate committed artifacts (`kit artifacts` + `eval/run.py --artifacts`)
  status             Show running background eval/proxy logs

Environment variables (set in your cloud shell, never committed to git):
  VERTEXAI_PROJECT   Google Cloud project id for Vertex AI model proxy
  HF_TOKEN           Hugging Face token for the dev-set dataset
  PLE_KIT_DIR        Path to sibling competition kit (default: ../ple)
EOF
}

ensure_kit() {
  if [ ! -d "$KIT_DIR" ]; then
    echo "ERROR: Competition kit not found at $KIT_DIR"
    echo "Clone it as a sibling directory (never inside $ENTRY_DIR):"
    echo "  git clone https://github.com/google-research/ple.git \"$KIT_DIR\""
    exit 1
  fi
}

ensure_env_file() {
  if [ ! -f "$ENV_FILE" ]; then
    echo "ERROR: $ENV_FILE not found. Start the proxy first:"
    echo "  export VERTEXAI_PROJECT=<your-gcp-project>"
    echo "  export HF_TOKEN=<your-hf-token>"
    echo "  bash scripts/cloud/run_cloud_ple.sh proxy"
    exit 1
  fi
}

cmd="${1:-help}"
shift || true

case "$cmd" in
  tests)
    PY="$ENTRY_DIR/.venv-cloud/bin/python"
    if [ ! -x "$PY" ]; then
      PY="$(command -v python3)"
    fi
    cd "$ENTRY_DIR"
    "$PY" check_requirements.py || true
    PYTHONWARNINGS=ignore "$PY" -m unittest \
      tests.test_aec_plan tests.test_agents_md_rules tests.test_deadline_budget \
      tests.test_engineering_agent tests.test_incremental_equivalence tests.test_no_secrets \
      tests.test_ple_adapter tests.test_ple_official tests.test_zz_isolation
    ;;

  proxy)
    ensure_kit
    if [ -z "${VERTEXAI_PROJECT:-}" ]; then
      echo "ERROR: VERTEXAI_PROJECT is not set."
      exit 1
    fi
    KEY="$(openssl rand -hex 24)"
    umask 077
    {
      echo "MODEL_PROXY_URL=http://localhost:4000"
      echo "MODEL_PROXY_KEY=$KEY"
      if [ -n "${HF_TOKEN:-}" ]; then
        echo "HF_TOKEN=$HF_TOKEN"
      fi
    } > "$ENV_FILE"
    export MODEL_PROXY_KEY="$KEY"
    export MODEL_PROXY_URL="http://localhost:4000"
    export VERTEXAI_PROJECT
    nohup bash -c "cd '$KIT_DIR' && exec kit/model_proxy/start.sh" > "$LOG_DIR/proxy.log" 2>&1 &
    echo "[cloud] Waiting for model proxy at http://localhost:4000..."
    for _ in $(seq 1 90); do
      if curl -fs http://localhost:4000/health/liveliness >/dev/null 2>&1; then
        echo "[cloud] Model proxy is live. Credentials saved to $ENV_FILE"
        exit 0
      fi
      sleep 2
    done
    echo "ERROR: Proxy did not become ready. Tail of $LOG_DIR/proxy.log:"
    tail -n 40 "$LOG_DIR/proxy.log" || true
    exit 1
    ;;

  check)
    ensure_kit
    ensure_env_file
    set -a
    # shellcheck disable=SC1090
    source "$ENV_FILE"
    set +a
    cd "$KIT_DIR"
    uv run python -m kit check "$ENTRY_DIR" --cancel-test "$@"
    ;;

  eval)
    ensure_kit
    ensure_env_file
    cd "$KIT_DIR"
    if [ $# -ge 1 ] && [ -n "${1:-}" ]; then
      TASK_ID="$1"
      shift
      uv run python eval/run.py "$ENTRY_DIR" --env-file "$ENV_FILE" --tasks "$TASK_ID" "$@"
    else
      uv run python eval/run.py "$ENTRY_DIR" --env-file "$ENV_FILE" "$@"
    fi
    ;;

  eval-bg)
    ensure_kit
    ensure_env_file
    LOG_FILE="$LOG_DIR/eval-$(date +%Y%m%d-%H%M%S).log"
    nohup bash "$ENTRY_DIR/scripts/cloud/run_cloud_ple.sh" eval "$@" > "$LOG_FILE" 2>&1 &
    PID=$!
    echo "[cloud] Started background eval (PID $PID)."
    echo "[cloud] You can safely close your laptop. Reattach anytime with:"
    echo "        tail -f \"$LOG_FILE\""
    ;;

  artifacts)
    ensure_kit
    ensure_env_file
    cd "$KIT_DIR"
    uv run python -m kit artifacts "$ENTRY_DIR"
    uv run python eval/run.py --artifacts "$ENTRY_DIR" --env-file "$ENV_FILE"
    ;;

  status)
    echo "=== Proxy log ($LOG_DIR/proxy.log) ==="
    tail -n 15 "$LOG_DIR/proxy.log" 2>/dev/null || echo "(no proxy log yet)"
    echo "=== Latest eval log ==="
    LATEST="$(ls -t "$LOG_DIR"/eval-*.log 2>/dev/null | head -n 1 || true)"
    if [ -n "$LATEST" ]; then
      echo "File: $LATEST"
      tail -n 25 "$LATEST"
    else
      echo "(no background eval log yet)"
    fi
    ;;

  help|-h|--help)
    usage
    ;;

  *)
    echo "Unknown command: $cmd"
    usage
    exit 1
    ;;
esac
