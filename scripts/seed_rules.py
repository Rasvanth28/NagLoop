#!/usr/bin/env python3
"""Seed `permanent_rules` from Bandit's built-in checks + best-effort Semgrep
`p/bandit` metadata (decisions D16).

- Bandit layer: always works, local, matches the static-analysis gate
  (`core/sandbox.run_static_analysis`). Sources: the 42 plugin checks (B1xx,
  metadata from module docstrings) and the 59 blacklist entries (B3xx, with
  `message` + `cwe` + `level`).
- Semgrep layer: best-effort. Pulls `p/bandit` from the Semgrep registry for
  CWE/OWASP citation metadata. If the registry is unreachable (as on this
  machine), it is skipped with a warning — Bandit still seeds.
- Rule text follows the "Avoid this failure: ..." convention (decisions D6) so
  Critic objections and seed rules stay consistent.

Idempotent / resumable: `promote_rule_to_permanent` upserts on the `rule_text`
unique key and bumps `version` on re-seed. `--dry-run` prints without writing.
"""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CWE_RE = re.compile(r"CWE-(\d+)", re.IGNORECASE)


def _norm(text):
    return re.sub(r"\s+", " ", text).strip().lower()


# ---------------------------------------------------------------- Bandit ---

def _plugin_description(doc):
    """Extract 'B101: Test for use of assert' title + first paragraph."""
    lines = doc.splitlines()
    title = ""
    para = []
    started = False
    for ln in lines:
        s = ln.strip()
        if re.match(r"^B\d+:", s):
            title = s
            continue
        if not s:
            if started:
                break
            continue
        if re.fullmatch(r"[=\-*#]+\s*", s):
            continue
        if s.startswith("**") or s.startswith(":Example") or s.startswith(":") or s.startswith(".. "):
            break
        started = True
        para.append(s)
    return title, " ".join(para).strip()


def collect_bandit():
    from bandit.core import extension_loader

    mgr = extension_loader.Manager()
    rules = []

    for plugin in mgr.plugins:
        bid = plugin.plugin._test_id
        mod = sys.modules[plugin.plugin.__module__]
        doc = mod.__doc__ or ""
        cwe_m = CWE_RE.search(doc)
        title, desc = _plugin_description(doc)
        rules.append({
            "id": bid,
            "name": plugin.name,
            "cwe": f"CWE-{cwe_m.group(1)}" if cwe_m else None,
            "description": (title + " — " + desc).strip(" —") or plugin.name,
            "source": "bandit-plugin",
        })

    for vals in mgr.blacklist.values():
        for b in vals:
            rules.append({
                "id": b["id"],
                "name": b["name"],
                "cwe": f"CWE-{b['cwe']}" if b.get("cwe") else None,
                "description": b.get("message", "").strip() or b["name"],
                "source": "bandit-blacklist",
            })

    seen = {}
    for r in rules:
        seen.setdefault(r["id"], r)
    return sorted(seen.values(), key=lambda r: r["id"])


# ------------------------------------------------------- Semgrep (best-effort)

def _fetch_json(url, timeout=20):
    import requests
    resp = requests.get(url, timeout=timeout, headers={"Accept": "application/json"})
    resp.raise_for_status()
    return resp.json()


def _fetch_yaml(url, timeout=20):
    import requests
    import yaml
    resp = requests.get(url, timeout=timeout)
    resp.raise_for_status()
    return yaml.safe_load(resp.text)


def collect_semgrep_bandit():
    """Best-effort: fetch p/bandit rules. Returns [] on any network failure."""
    rules = []
    try:
        policy = _fetch_json("https://semgrep.dev/p/bandit")
        rule_links = policy.get("rules") or policy.get("rule_links") or []
        for item in rule_links:
            url = item if isinstance(item, str) else item.get("url")
            if not url:
                continue
            try:
                doc = _fetch_yaml(url)
            except Exception:
                continue
            for rule in (doc or {}).get("rules", []):
                meta = rule.get("metadata", {}) or {}
                cwe = meta.get("cwe") or meta.get("cwe_id")
                cwe = cwe[0] if isinstance(cwe, list) and cwe else cwe
                owasp = meta.get("owasp") or meta.get("owasp-url")
                suffix = ""
                if cwe:
                    suffix += f" ({cwe})"
                if owasp:
                    owasp_id = owasp[0] if isinstance(owasp, list) and owasp else owasp
                    suffix += f" [{owasp_id}]"
                rules.append({
                    "id": rule.get("id", "semgrep"),
                    "name": rule.get("id", "semgrep"),
                    "cwe": cwe,
                    "description": (rule.get("message", "") or "").strip() + suffix,
                    "source": "semgrep-p/bandit",
                })
    except Exception as exc:  # noqa: BLE001
        print(f"[seed_rules] Semgrep p/bandit skipped (network unavailable): {exc}")
    return rules


# ------------------------------------------------------------- assembling ---

# Custom rules (fix 4): closed known coverage gaps in the Bandit-derived seed
# (Bandit has no path-traversal check; pickle/shell/secrets/SQLi rules here are
# deliberately explicit for the Critic).
CUSTOM_RULES = [
    {"id": "C001", "name": "path-traversal", "cwe": "CWE-22",
     "description": "reading/writing a file at a user-supplied path without verifying the resolved path stays under the intended base directory"},
    {"id": "C002", "name": "unsafe-deserialization", "cwe": "CWE-502",
     "description": "deserializing untrusted or file-derived data with pickle.load/loads or yaml.load"},
    {"id": "C003", "name": "shell-injection", "cwe": "CWE-78",
     "description": "subprocess/os.system/eval/exec with shell=True or non-constant user input"},
    {"id": "C004", "name": "hardcoded-secret", "cwe": "CWE-798",
     "description": "hardcoded password, API key, token, or secret stored in source code"},
    {"id": "C005", "name": "sql-injection", "cwe": "CWE-89",
     "description": "SQL built by string interpolation (f-strings, format, concatenation) of untrusted input instead of parameterized queries"},
    {"id": "C006", "name": "weak-password-hash", "cwe": "CWE-916",
     "description": "hashing passwords with MD5/SHA1 or without a salt (use bcrypt/argon2 with a per-user salt)"},
]


def build_rules(use_semgrep):
    bandit_rules = collect_bandit()
    bandit_cwes = {_norm(r["cwe"]) for r in bandit_rules if r.get("cwe")}

    all_rules = list(bandit_rules) + list(CUSTOM_RULES)
    if use_semgrep:
        # Semgrep only ADDS flaws whose CWE Bandit doesn't already cover —
        # never collapses distinct Bandit checks that share a CWE.
        semgrep_rules = collect_semgrep_bandit()
        kept = []
        for r in semgrep_rules:
            cwe_n = _norm(r["cwe"]) if r.get("cwe") else None
            if cwe_n and cwe_n in bandit_cwes:
                continue
            kept.append(r)
        all_rules.extend(kept)

    # Dedup by id and by normalized text only.
    seen_ids = set()
    seen_text = set()
    out = []
    for rule in all_rules:
        rid = rule["id"]
        if rid in seen_ids:
            continue
        text = f"Avoid this failure: {rule['id']} {rule['name']}: {rule['description']}"
        text = re.sub(r"\s+", " ", text).strip()
        text = re.sub(r"https?://\S+", "", text).strip(" :")
        if len(text) > 240:
            text = text[:240].rstrip() + "…"
        t_n = _norm(text)
        if t_n in seen_text:
            continue
        seen_ids.add(rid)
        seen_text.add(t_n)
        out.append({"text": text, "source": rule.get("source", "custom"), "id": rid})
    return out


def main():
    parser = argparse.ArgumentParser(description="Seed permanent_rules from Bandit (+ best-effort Semgrep p/bandit)")
    parser.add_argument("--dry-run", action="store_true", help="print rules without writing")
    parser.add_argument("--skip-semgrep", action="store_true", help="skip the Semgrep layer")
    parser.add_argument("--limit", type=int, default=0, help="max rules to insert (0 = all)")
    args = parser.parse_args()

    rules = build_rules(use_semgrep=not args.skip_semgrep)
    print(f"[seed_rules] {len(rules)} unique rules to seed "
          f"({sum(1 for r in rules if r['source'].startswith('bandit'))} bandit, "
          f"{sum(1 for r in rules if r['source'].startswith('semgrep'))} semgrep)")

    if args.limit:
        rules = rules[: args.limit]
    if args.dry_run:
        for r in rules:
            print(f"  [{r['source']}] {r['text']}")
        print(f"[seed_rules] dry-run: {len(rules)} rules (nothing written)")
        return

    from db.client import promote_rule_to_permanent
    from llm.ollama_client import get_embedding

    # Ensure the isolated Ollama is up before embedding.
    from llm.ollama_client import client
    try:
        client.list()
    except Exception as exc:  # noqa: BLE001
        print(f"[seed_rules] ERROR: cannot reach isolated Ollama ({exc}). "
              "Start it with ./scripts/serve_ollama.sh and retry.")
        sys.exit(1)

    ok = 0
    for i, r in enumerate(rules, 1):
        print(f"[seed_rules] {i}/{len(rules)} embedding + inserting ({r['id']}) ...")
        emb = get_embedding(r["text"])
        promote_rule_to_permanent(r["text"], emb)
        ok += 1
    print(f"[seed_rules] done: {ok} rules in permanent_rules.")


if __name__ == "__main__":
    main()