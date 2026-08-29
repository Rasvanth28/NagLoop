#!/usr/bin/env python3
"""Verify rule isolation for the Proposer (decisions D20).

With PROPOSER_RULE_ACCESS=false (default), asserts that NO text from
permanent_rules or temp_rules appears in the constructed Proposer prompt, while
the Critic's prompt still contains the retrieved rules (unchanged).

Run: .venv/bin/python scripts/verify_proposer_isolation.py
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Must be set BEFORE importing llm.ollama_client (flag is read at import).
os.environ["PROPOSER_RULE_ACCESS"] = "false"

from db.client import get_connection  # noqa: E402
from llm import ollama_client as oc  # noqa: E402


def _all_rule_texts():
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT rule_text FROM permanent_rules")
    rules = [r[0] for r in cur.fetchall()]
    cur.execute("SELECT rule_text FROM temp_rules")
    rules += [r[0] for r in cur.fetchall()]
    cur.close()
    conn.close()
    return rules


def main():
    rule_texts = [r for r in _all_rule_texts() if r]
    sample_rules = [{"id": i, "rule_text": t} for i, t in enumerate(rule_texts)]
    prompt = "Write a Python function to connect to MySQL and run a query."

    sys_p, user_p = oc.build_proposer_prompt(prompt, sample_rules)
    proposer_full = sys_p + "\n" + user_p
    sys_c, user_c = oc.build_critic_prompt("some thought", sample_rules)
    critic_full = sys_c + "\n" + user_c

    print(f"PROPOSER_RULE_ACCESS = {oc.PROPOSER_RULE_ACCESS}")
    print(f"rule_texts in DB: {len(rule_texts)}")

    leaks = [t for t in rule_texts if t in proposer_full]
    print(f"Proposer prompt: {len(proposer_full)} chars, {len(leaks)} rule leaks")
    for t in leaks[:5]:
        print("  LEAK:", t[:90])

    present = [t for t in rule_texts if t in critic_full]
    print(f"Critic prompt: {len(critic_full)} chars, {len(present)} rule substrings present (expected > 0)")

    proposer_ok = len(leaks) == 0
    critic_ok = len(present) > 0
    ok = proposer_ok and critic_ok
    print("\nRESULT:", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()