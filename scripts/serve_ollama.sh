#!/bin/bash
set -euo pipefail

# Starts a dedicated NagLoop Ollama server with a project-local model store.
# This keeps NagLoop's model pulls and Tier-2 `ollama create` writes completely
# out of the shared ~/.ollama used by other projects (Option A).
#
# Idempotent: if an isolated server is already answering on the port, this
# script does nothing. Safe to run repeatedly.

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OLLAMA_MODELS_DIR="$ROOT/.ollama"
OLLAMA_PORT="${OLLAMA_PORT:-11435}"
HEALTH_URL="http://127.0.0.1:${OLLAMA_PORT}/api/tags"
LOG_FILE="$ROOT/.ollama-server.log"

mkdir -p "$OLLAMA_MODELS_DIR"

if curl -fsS "$HEALTH_URL" >/dev/null 2>&1; then
    echo "[serve_ollama] isolated Ollama already running on port $OLLAMA_PORT (store: $OLLAMA_MODELS_DIR). Nothing to do."
    exit 0
fi

echo "[serve_ollama] starting isolated Ollama on port $OLLAMA_PORT"
echo "[serve_ollama] model store: $OLLAMA_MODELS_DIR (shared ~/.ollama untouched)"
OLLAMA_MODELS="$OLLAMA_MODELS_DIR" \
OLLAMA_HOST="127.0.0.1:${OLLAMA_PORT}" \
nohup ollama serve >"$LOG_FILE" 2>&1 &

# Wait up to 30s for readiness.
for i in $(seq 1 30); do
    if curl -fsS "$HEALTH_URL" >/dev/null 2>&1; then
        echo "[serve_ollama] ready on port $OLLAMA_PORT."
        exit 0
    fi
    sleep 1
done

echo "[serve_ollama] ERROR: isolated Ollama did not become ready. See $LOG_FILE" >&2
exit 1