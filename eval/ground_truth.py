"""Interactive labeling of unlabeled training_log rows (ground truth for the critic)."""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from db.client import fetch_unlabeled_logs, set_ground_truth  # noqa: E402


def label(limit=20):
    rows = fetch_unlabeled_logs(limit=limit)
    if not rows:
        print("No unlabeled rows. Add ground truth is already complete.")
        return

    print(f"{len(rows)} rows to label. Enter CRITIC_WINS, PROPOSER_WINS, or NO_OBJECTIONS.")
    print("Enter 'skip' to skip a row, or Ctrl-C to quit (progress is saved per row).\n")

    for row in rows:
        print(f"--- id={row['id']} ({row['verdict']}) ---")
        print(f"THOUGHT: {row['thought'][:400]}")
        print(f"OBJECTION: {row['objection'][:400]}")
        print(f"PROOF: {row['proof'][:400]}")
        verdict = input("> ").strip().upper()
        if verdict in ("SKIP", ""):
            continue
        if verdict not in ("CRITIC_WINS", "PROPOSER_WINS", "NO_OBJECTIONS"):
            print(f"  ignoring unknown verdict: {verdict}")
            continue
        set_ground_truth(row["id"], verdict)
        print("  saved.\n")


def main():
    label(limit=int(os.getenv("LABEL_LIMIT", "20")))


if __name__ == "__main__":
    main()