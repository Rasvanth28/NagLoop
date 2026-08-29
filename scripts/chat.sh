#!/bin/bash
set -euo pipefail
# Run the NagLoop loop against a prompt WITHOUT any shell/Python quoting issues.
#
# Usage:
#   ./scripts/chat.sh /path/to/prompt.txt     # prompt from a file
#   printf 'your prompt' | ./scripts/chat.sh  # prompt piped via stdin
#
# Streams the full chain of thought ([THOUGHT], [CRITIC], [PROOF], [THINKER],
# [FINAL_CODE]) plus the JSON result (resolution, rounds_used, severity_mix,
# notes). Requires the isolated Ollama (11435) to be running.

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [ $# -ge 1 ] && [ -f "$1" ]; then
    PROMPT_FILE="$1"
elif [ ! -t 0 ]; then
    PROMPT_FILE="$(mktemp)"
    cat > "$PROMPT_FILE"
    trap 'rm -f "$PROMPT_FILE"' EXIT
else
    echo "usage: ./scripts/chat.sh [prompt_file]   (or pipe the prompt via stdin)" >&2
    exit 1
fi

VERBOSE=true NAGLOOP_PROMPT_FILE="$PROMPT_FILE" .venv/bin/python -c "
import json, os
from core.nagloop import run_nagloop
with open(os.environ['NAGLOOP_PROMPT_FILE']) as f:
    prompt = f.read().strip()
res = run_nagloop(prompt)
print()
print('=' * 60)
print(json.dumps(res, indent=2, default=str))
"