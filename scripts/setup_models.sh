#!/bin/bash
set -euo pipefail

# Prepares the ISOLATED NagLoop Ollama store. Never touches the shared ~/.ollama.
#
# Strategy: prefer a LOCAL import from the machine's existing shared store
# (no download, hardlinks blobs, shared store is only read). Fall back to
# `ollama pull` ONLY for models that don't exist locally. Then downloads the
# HF-format base model (needed for Tier 2 MLX training only).

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export OLLAMA_HOST="${OLLAMA_HOST:-http://127.0.0.1:11435}"

# Ensure the isolated server is running before pulling into its store.
"$ROOT/scripts/serve_ollama.sh"

# 1. Local import (no network) — idempotent, skips already-present models.
echo "Importing models from the local shared store..."
"$ROOT/scripts/import_models.sh"

# 2. Network fallback for anything still missing.
echo "Checking for models still missing from the isolated store..."
MISSING=()
for model in qwen2.5-coder:7b qwen2.5:3b llama3:8b-instruct-q4_K_M nomic-embed-text; do
    if ! ollama list 2>/dev/null | awk '{print $1}' | grep -qx "$model"; then
        MISSING+=("$model")
    fi
done

if [ "${#MISSING[@]}" -gt 0 ]; then
    echo "Missing locally; pulling from Ollama registry (network required): ${MISSING[*]}"
    for model in "${MISSING[@]}"; do
        ollama pull "$model"
    done
else
    echo "All four inference models are present in the isolated store. No download needed."
fi

# 3. HF-format base model for MLX Tier 2 training (network required, ~5.9 GB).
echo "Downloading Qwen/Qwen2.5-3B-Instruct for MLX Tier 2 training..."
BASE_DIR="$ROOT/models/Qwen2.5-3B-Instruct"
if [ -d "$BASE_DIR" ] && [ -f "$BASE_DIR/config.json" ]; then
    echo "  HF base model already present, skipping."
else
    if ! command -v huggingface-cli &> /dev/null; then
        echo "  huggingface-cli not found, installing..."
        pip install -U "huggingface_hub[cli]"
    fi
    huggingface-cli download Qwen/Qwen2.5-3B-Instruct --local-dir "$BASE_DIR"
fi

echo "Model setup complete!"