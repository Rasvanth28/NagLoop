#!/bin/bash
set -euo pipefail
# Resumable download of the HF-format base model for MLX Tier 2 Critic training
# (Qwen/Qwen2.5-3B-Instruct). Interrupt anytime (Ctrl-C / kill the process);
# re-running resumes where it left off (huggingface_hub downloads are
# chunk-resumable and skip already-complete files).

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BASE_DIR="$ROOT/models/Qwen2.5-3B-Instruct"
HF_CLI="$ROOT/.venv/bin/hf"
[ -x "$HF_CLI" ] || HF_CLI="$(command -v huggingface-cli || echo huggingface-cli)"

# Already complete? config.json present AND all weight shards downloaded
# (size-based shard check: config.json's total_size in model.safetensors.index.json
# would need hashing to be exact — presence of all index-listed shards is the gate).
if [ -f "$BASE_DIR/config.json" ]; then
    missing=0
    while IFS= read -r shard; do
        [ -f "$BASE_DIR/$shard" ] || missing=1
    done < <(cd "$BASE_DIR" && .venv/bin/python -c "
import json, sys
idx = json.load(open('model.safetensors.index.json'))
print('\n'.join(sorted(set(idx['weight_map'].values()))))
" 2>/dev/null || echo "model-00001-of-00002.safetensors model-00002-of-00002.safetensors")
    if [ "$missing" = "0" ]; then
        echo "[critic-base] model already complete at $BASE_DIR."
        exit 0
    fi
fi

mkdir -p "$BASE_DIR"
echo "[critic-base] downloading Qwen/Qwen2.5-3B-Instruct -> $BASE_DIR (resumable)..."
"$HF_CLI" download Qwen/Qwen2.5-3B-Instruct --local-dir "$BASE_DIR"
echo "[critic-base] download complete."