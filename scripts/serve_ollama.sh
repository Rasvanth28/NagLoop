#!/bin/bash
set -euo pipefail

# Starts TWO persistent NagLoop Ollama servers (speed): one for the 7B/8B family
# (Proposer + Critic, port 11435) and one for the 3B family (Thinker + Embedder,
# port 11436). Each keeps its own family resident so the loop never evicts or
# reloads a model mid-run across families.
#
# Both share the project-local model store (.ollama/) — read-only serving is
# safe for content-addressed blobs; do pulls/creates from ONE instance.
#
# Idempotent: health-checks each port first, never spawns duplicates.

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OLLAMA_MODELS_DIR="$ROOT/.ollama"

BIG_PORT="${OLLAMA_PORT_BIG:-11435}"
SMALL_PORT="${OLLAMA_PORT_SMALL:-11436}"
BIG_URL="http://127.0.0.1:${BIG_PORT}/api/tags"
SMALL_URL="http://127.0.0.1:${SMALL_PORT}/api/tags"

mkdir -p "$OLLAMA_MODELS_DIR"

start_one() {
    local port="$1"
    local health="$2"
    local tag="$3"
    local label="$4"
    local log="$ROOT/.ollama-${tag}.log"
    if curl -fsS "$health" >/dev/null 2>&1; then
        echo "[serve_ollama] ${label} already running on port $port."
        return 0
    fi
    echo "[serve_ollama] starting ${label} on port $port (store: $OLLAMA_MODELS_DIR)"
    OLLAMA_MODELS="$OLLAMA_MODELS_DIR" \
    OLLAMA_HOST="127.0.0.1:${port}" \
    OLLAMA_MAX_LOADED_MODELS=2 \
    nohup ollama serve >"$log" 2>&1 &
    for i in {1..30}; do
        if curl -fsS "$health" >/dev/null 2>&1; then
            echo "[serve_ollama] ${label} ready."
            return 0
        fi
        sleep 1
    done
    echo "[serve_ollama] ERROR: ${label} did not become ready. See $log" >&2
    return 1
}

start_one "$BIG_PORT" "$BIG_URL" "big" "big(7b/8b: Proposer+Critic)"
start_one "$SMALL_PORT" "$SMALL_URL" "small" "small(3b: Thinker+Embedder)"