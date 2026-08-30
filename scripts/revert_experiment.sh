#!/bin/bash
set -euo pipefail
# Reverts the "naggy critic experiment" to the pre-experiment state.
#
# Restores:
#   - .env from .env.pre-experiment
#   - permanent_rules from permanent_rules_backup.json
#   - removes the qwen2.5-coder:7b-nagloop instance tag (best-effort)
#
# After running, restart the API:
#   VERBOSE=true PYTHONUNBUFFERED=1 nohup .venv/bin/uvicorn api.main:app --host 127.0.0.1 --port 8000 > .uvicorn.log 2>&1 &

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [ -f .env.pre-experiment ]; then
    cp .env.pre-experiment .env
    echo "restored .env from .env.pre-experiment"
else
    echo "WARN: .env.pre-experiment missing; .env not changed." >&2
fi

.venv/bin/python - <<'PY'
import json, sys
sys.path.insert(0, ".")
from db.client import get_connection
try:
    rows = json.load(open("permanent_rules_backup.json"))
except FileNotFoundError:
    print("WARN: permanent_rules_backup.json missing; rules not restored."); sys.exit(0)
c = get_connection(); cur = c.cursor()
cur.execute("TRUNCATE TABLE permanent_rules")
for r in rows:
    cur.execute("INSERT INTO permanent_rules (rule_text, embedding, version) VALUES (%s, %s, %s)",
                (r["rule_text"], r["embedding"], r["version"]))
c.commit()
cur.execute("SELECT COUNT(*) FROM permanent_rules")
print("permanent_rules restored:", cur.fetchone()[0])
cur.close(); c.close()
PY

if OLLAMA_HOST=http://127.0.0.1:11435 ollama list 2>/dev/null | awk '$1=="qwen2.5:3b-nagloop"'; then
    OLLAMA_HOST=http://127.0.0.1:11435 ollama rm qwen2.5:3b-nagloop >/dev/null 2>&1
    echo "removed qwen2.5:3b-nagloop"
else
    echo "qwen2.5:3b-nagloop not present; nothing to remove."
fi

# also remove the (unused) 7B-coder instance if it was created earlier
if OLLAMA_HOST=http://127.0.0.1:11435 ollama list 2>/dev/null | awk '$1=="qwen2.5-coder:7b-nagloop"'; then
    OLLAMA_HOST=http://127.0.0.1:11435 ollama rm qwen2.5-coder:7b-nagloop >/dev/null 2>&1
    echo "removed qwen2.5-coder:7b-nagloop"
fi

# D22 dedicated reviewer instance (remove only for a FULL revert of the D22 feature;
# keep it if you still use ENABLE_CODE_REVIEW with CODE_REVIEWER_MODEL=qwen2.5-coder:7b-reviewer)
if [ "${REMOVE_REVIEWER:-0}" = "1" ]; then
    if OLLAMA_HOST=http://127.0.0.1:11435 ollama list 2>/dev/null | awk '$1=="qwen2.5-coder:7b-reviewer"'; then
        OLLAMA_HOST=http://127.0.0.1:11435 ollama rm qwen2.5-coder:7b-reviewer >/dev/null 2>&1
        echo "removed qwen2.5-coder:7b-reviewer"
    fi
fi

echo "Revert complete. Restart the API to apply."