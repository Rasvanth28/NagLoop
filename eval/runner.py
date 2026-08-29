"""Per-prompt eval pipeline: baseline (no loop) vs NagLoop (full loop).

Runs are contamination-safe: EVAL_MODE disables temp-rule writes in nagloop
mode, and rows are tagged source='eval' so Tier 2 ignores them.
"""

import os
import sys
from pathlib import Path

# Allow running as `python -m eval.run_eval` from anywhere in the repo.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.claim_classifier import extract_code
from core.nagloop import run_nagloop
from db.client import log_eval_result
from eval.verdicts import compute_verdict
from llm.ollama_client import PROPOSER_MODEL, CRITIC_MODEL, THINKER_MODEL, EMBEDDER_MODEL


def load_dataset(set_name):
    path = Path(__file__).resolve().parent / "datasets" / f"{set_name}.jsonl"
    rows = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(__import__("json").loads(line))
    return rows


def _collector(rounds):
    def on_round(round_num, objection, claim_type, verdict, severity=None):
        rounds.append({
            "round": round_num,
            "objection": objection,
            "claim_type": claim_type,
            "verdict": verdict,
            "severity": severity,
        })
    return on_round


def _run_one(mode, set_name, prompt_data):
    prompt = prompt_data["prompt"]
    critic_verdict = None
    rounds = []

    if mode == "baseline":
        from llm.ollama_client import generate_code_direct
        code = generate_code_direct(prompt)
        resolution = "converged"
    else:
        os.environ["EVAL_MODE"] = "true"
        result = run_nagloop(prompt, on_round=_collector(rounds))
        os.environ["EVAL_MODE"] = "false"
        code = result["code"]
        resolution = result["resolution"]

    if rounds:
        critic_verdict = rounds[0]["objection"]

    extracted = extract_code(code)
    passed, metrics = compute_verdict(set_name, prompt_data, extracted or code, critic_verdict)
    metrics["resolution"] = resolution

    return {
        "prompt_id": prompt_data["id"],
        "mode": mode,
        "code": code,
        "critic_verdict": critic_verdict,
        "verdict": "PASS" if passed else "FAIL",
        "metrics": metrics,
        "ground_truth": prompt_data.get("critic_truth", {}).get("expected"),
    }


def run_prompts(mode, set_name):
    rows = load_dataset(set_name)
    results = []
    for prompt_data in rows:
        print(f"[EVAL:{mode}:{set_name}] {prompt_data['id']} ...")
        results.append(_run_one(mode, set_name, prompt_data))
    return results


def persist_results(run_id, results):
    for r in results:
        log_eval_result(
            run_id=run_id,
            prompt_id=r["prompt_id"],
            mode=r["mode"],
            code=r["code"],
            critic_verdict=r["critic_verdict"],
            verdict=r["verdict"],
            metrics=r["metrics"],
            ground_truth=r["ground_truth"],
            confidence=None,
        )