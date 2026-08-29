#!/usr/bin/env python3
"""Diagnostics over a time window for tuning MAX_THINKER_ROUNDS and the Critic's
aggressiveness (decisions D17 / changelog step 6).

Reports, from `loop_runs` + `training_log`:
  - distribution of rounds-used per request
  - % forced_stop vs converged
  - severity mix of objections (per request from loop_runs; per written round
    from training_log)

Usage:
  python3 scripts/report_diagnostics.py --days 7
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from db.client import get_connection  # noqa: E402


def _pct(n, total):
    return "n/a" if not total else f"{100 * n / total:.1f}%"


def main():
    parser = argparse.ArgumentParser(description="NagLoop loop diagnostics")
    parser.add_argument("--days", type=int, default=7, help="look-back window in days")
    args = parser.parse_args()

    conn = get_connection()
    cur = conn.cursor(dictionary=True)
    window = "created_at >= NOW() - INTERVAL %s DAY"
    cur.execute(f"SELECT COUNT(*) n FROM loop_runs WHERE {window}", (args.days,))
    total = cur.fetchone()["n"]
    print(f"== loop_runs diagnostics (last {args.days} day(s), n={total}) ==\n")

    if not total:
        print("No loop runs in window yet.")
        cur.close()
        conn.close()
        return

    cur.execute(
        f"SELECT resolution_type, COUNT(*) n FROM loop_runs WHERE {window} GROUP BY resolution_type",
        (args.days,),
    )
    res_dist = {r["resolution_type"]: r["n"] for r in cur.fetchall()}
    conv = res_dist.get("converged", 0)
    forced = res_dist.get("forced_stop", 0)
    print("Resolution split:")
    print(f"  converged   : {conv} ({_pct(conv, total)})")
    print(f"  forced_stop : {forced} ({_pct(forced, total)})")
    print()

    cur.execute(
        f"SELECT rounds_used, COUNT(*) n FROM loop_runs WHERE {window} GROUP BY rounds_used ORDER BY rounds_used",
        (args.days,),
    )
    print("Rounds-used distribution:")
    for r in cur.fetchall():
        print(f"  {r['rounds_used']} round(s): {r['n']} ({_pct(r['n'], total)})")
    print()

    cur.execute(f"SELECT severity_mix FROM loop_runs WHERE {window}", (args.days,))
    mix = {"CRITICAL": 0, "MODERATE": 0, "STYLISTIC": 0}
    for r in cur.fetchall():
        for k, v in (json.loads(r["severity_mix"]) or {}).items():
            mix[k] = mix.get(k, 0) + v
    print("Severity mix (per request, from loop_runs):")
    for k in ("CRITICAL", "MODERATE", "STYLISTIC"):
        print(f"  {k}: {mix[k]}")
    print()

    cur.execute(
        f"SELECT severity, COUNT(*) n FROM training_log WHERE {window} GROUP BY severity",
        (args.days,),
    )
    print("Severity of written training_log rounds (converged CRITICAL/MODERATE only):")
    rows = cur.fetchall()
    if rows:
        for r in rows:
            print(f"  {r['severity']}: {r['n']}")
    else:
        print("  (none)")
    print()

    print("Tuning note (decisions D17): high forced_stop% => raise MAX_THINKER_ROUNDS or "
          "soften the floor; high STYLISTIC share => critic checklist may be too aggressive.")

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()