#!/bin/bash
set -euo pipefail

# Imports NagLoop's models into the ISOLATED store (.ollama) from the machine's
# SHARED store (~/.ollama/models) WITHOUT re-downloading and WITHOUT touching the
# shared store (it is only ever read).
#
# - Blobs are content-addressed (sha256) and immutable, so we HARD-LINK them
#   (~0 disk cost). If either store ever prunes a blob, the other keeps its own
#   link (the inode survives).
# - Manifests are tiny; we COPY them.
# - A fully-downloaded but un-finalized blob from a failed `ollama pull` (named
#   `sha256-...-partial` with matching size) is renamed in place instead.
#
# Resumable: re-running is a no-op for already-imported models.

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ISO="$ROOT/.ollama"
SHARED="${OLLAMA_SHARED_STORE:-$HOME/.ollama/models}"
MANIFEST_DIR="$SHARED/manifests/registry.ollama.ai/library"

MODELS=(
  "qwen2.5-coder:7b"
  "qwen2.5:3b"
  "llama3:8b-instruct-q4_K_M"
  "nomic-embed-text:latest"
)

mkdir -p "$ISO/blobs"

for spec in "${MODELS[@]}"; do
  name="${spec%%:*}"
  tag="${spec##*:}"
  src_manifest="$MANIFEST_DIR/$name/$tag"

  if [ ! -f "$src_manifest" ]; then
    echo "  ! $spec not found in shared store ($src_manifest); will need 'ollama pull'."
    continue
  fi

  digests=$(python3 - "$src_manifest" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
out = [d["config"]["digest"]] + [l["digest"] for l in d["layers"]]
print(" ".join(out))
PY
  )

  mkdir -p "$ISO/manifests/registry.ollama.ai/library/$name"
  cp "$src_manifest" "$ISO/manifests/registry.ollama.ai/library/$name/$tag"

  for dg in $digests; do
    blob="sha256-${dg#sha256:}"
    final="$ISO/blobs/$blob"
    partial="$ISO/blobs/$blob-partial"
    src="$SHARED/blobs/$blob"

    if [ -f "$final" ]; then
      continue
    elif [ -f "$partial" ] && [ -f "$src" ] \
         && [ "$(stat -f%z "$partial")" = "$(stat -f%z "$src")" ] \
         && [ "$(shasum -a 256 "$partial" | awk '{print $1}')" = "${dg#sha256:}" ]; then
      # Fully downloaded AND content-verified by an earlier failed pull.
      # (Size alone is NOT enough — a corrupt partial had matching size.)
      mv "$partial" "$final"
      rm -f "$ISO"/blobs/"$blob"-partial-*
    else
      rm -f "$partial" "$ISO"/blobs/"$blob"-partial-*
      ln "$src" "$final"
    fi
  done

  echo "  + $spec imported"
done

echo "Done. Restart the isolated Ollama to pick up the new models:"
echo "  lsof -tiTCP:11435 -sTCP:LISTEN | xargs kill"
echo "  ./scripts/serve_ollama.sh"