"""Eval harness CLI.

Usage:
  python -m eval.run_eval --mode both --set security --out report.md
  python -m eval.run_eval --critic-ab qwen2.5:3b nagloop-critic:v<ts>
  python -m eval.run_eval --label
"""

import argparse
import datetime
import importlib
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from db.client import create_eval_run, finish_eval_run  # noqa: E402
from eval.report import render_report  # noqa: E402
from eval.runner import run_prompts  # noqa: E402
from llm.ollama_client import PROPOSER_MODEL, CRITIC_MODEL, THINKER_MODEL, EMBEDDER_MODEL  # noqa: E402

SETS = ["correctness", "security", "rules"]
MODES = ["baseline", "nagloop"]


def _run_id(mode, set_name):
    stamp = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
    return f"eval_{mode}_{set_name}_{stamp}"


def _resolve_sets(set_arg):
    return SETS if set_arg == "all" else [set_arg]


def _resolve_modes(mode_arg):
    return MODES if mode_arg == "both" else [mode_arg]


def main():
    parser = argparse.ArgumentParser(description="NagLoop evaluation harness")
    parser.add_argument("--mode", choices=["baseline", "nagloop", "both"], default="both")
    parser.add_argument("--set", choices=SETS + ["all"], default="all")
    parser.add_argument("--out", default="reports/eval_report.md")
    parser.add_argument("--label", action="store_true", help="interactively label unlabeled logs")
    parser.add_argument("--critic-ab", nargs=2, metavar=("CRITIC_A", "CRITIC_B"),
                        help="A/B two critic tags on the rules set")
    args = parser.parse_args()

    if args.label:
        from eval.ground_truth import label
        label()
        return

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)

    if args.critic_ab:
        _run_critic_ab(args.critic_ab[0], args.critic_ab[1], args.out)
        return

    all_results = []
    for set_name in _resolve_sets(args.set):
        for mode in _resolve_modes(args.mode):
            run_id = _run_id(mode, set_name)
            create_eval_run(
                run_id, mode, set_name,
                tags_pinned={"proposer": PROPOSER_MODEL, "critic": CRITIC_MODEL,
                             "thinker": THINKER_MODEL, "embedder": EMBEDDER_MODEL},
            )
            results = run_prompts(mode, set_name)
            persist_and_close(run_id, results)
            all_results.extend(results)

    combined_id = f"eval_combined_{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}"
    create_eval_run(combined_id, "both", args.set, tags_pinned={"combined": True})
    finish_eval_run(combined_id)
    _write_report(args.out, combined_id, all_results)


def persist_and_close(run_id, results):
    from eval.runner import persist_results
    persist_results(run_id, results)
    finish_eval_run(run_id)


def _run_critic_ab(critic_a, critic_b, out):
    from eval.runner import load_dataset
    from eval.runner import _run_one
    summary_a, summary_b = [], []
    rows = load_dataset("rules")
    for tag, acc in ((critic_a, summary_a), (critic_b, summary_b)):
        os.environ["CRITIC_MODEL"] = tag
        importlib.reload(sys.modules["llm.ollama_client"])
        for prompt_data in rows:
            print(f"[EVAL:critic-ab {tag}] {prompt_data['id']} ...")
            acc.append(_run_one("nagloop", "rules", prompt_data))

    results = summary_a + summary_b
    combined_id = f"eval_critic_ab_{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}"
    create_eval_run(combined_id, "critic-ab", "rules",
                    tags_pinned={"critic_a": critic_a, "critic_b": critic_b})
    persist_and_close(combined_id, results)

    a_summary = _critic_ab_line(critic_a, summary_a)
    b_summary = _critic_ab_line(critic_b, summary_b)
    body = render_report(combined_id, results, critic_a=a_summary, critic_b=b_summary)
    _write(args.out, body)


def _critic_ab_line(tag, results):
    from eval.metrics import critic_stats, pass_rate
    rate, n = pass_rate(results, mode="nagloop", set_name="rules")
    stats = critic_stats(results)
    return f"pass={rate * 100:.1f}% (n={n})" + (f", critic F1={stats['f1']}" if stats else "")


def _write(path, text):
    with open(path, "w") as f:
        f.write(text)
    print(f"Report written to {path}")


def _write_report(path, run_id, results):
    _write(path, render_report(run_id, results))


if __name__ == "__main__":
    main()