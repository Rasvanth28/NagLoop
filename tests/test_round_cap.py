"""Round-cap / severity-floor tests for the adversarial loop.

Mocks every model + DB call so no Ollama/MySQL is needed. Verifies the
escalating severity threshold terminates the loop at MAX_THINKER_ROUNDS and
that training_log only receives converged CRITICAL/MODERATE rounds.

Run: .venv/bin/python -m unittest tests.test_round_cap -v
"""

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Must be set BEFORE importing core.nagloop (it reads these at import time).
os.environ["MAX_THINKER_ROUNDS"] = "3"
os.environ["MAX_TOTAL_ROUNDS"] = "5"
os.environ["ENABLE_CODE_REVIEW"] = "false"

import core.nagloop as nl  # noqa: E402


def _patch(mocks):
    nl.get_embedding = mocks.get("embed", lambda t: [0.0] * 8)
    nl.get_relevant_rules = mocks.get("rules", lambda e: [])
    nl.generate_proposer_thought = mocks.get("proposer", lambda p, r: "plan")
    nl.generate_proposer_proof = mocks.get("proof", lambda t, o: "PROOF text")
    nl.generate_final_code = mocks.get("final", lambda p, t: "code")
    nl.generate_code_review = mocks.get("code_review", lambda code, rules: "NO_OBJECTIONS")
    nl.insert_training_log = mocks.get("ins_log", lambda *a, **k: None)
    nl.insert_temp_rule = mocks.get("ins_rule", lambda *a, **k: None)
    nl.insert_loop_run = mocks.get("ins_run", lambda *a, **k: None)
    nl.classify_claim = mocks.get("classify", lambda proof: ("subjective", None))
    nl.verify_checkable_claim = mocks.get("verify", lambda ct, c: (True, ""))
    nl.adjudicate_with_thinker = mocks.get("thinker", lambda t, o, p: "VERDICT: CRITIC_WINS")


class TestRoundCap(unittest.TestCase):
    def setUp(self):
        os.environ.pop("EVAL_MODE", None)

    def test_critic_always_critical_terminates_at_3(self):
        _patch({
            "critic": None,  # set below
            "classify": lambda proof: ("subjective", None),
            "thinker": lambda t, o, p: "VERDICT: CRITIC_WINS",
        })
        nl.generate_critic_nag = lambda thought, rules: "[CRITICAL] injection risk"
        res = nl.run_nagloop("prompt")
        self.assertEqual(res["resolution"], "forced_stop")
        self.assertEqual(res["rounds_used"], 3)
        self.assertEqual(res["severity_mix"]["CRITICAL"], 3)
        self.assertEqual(res["notes"], [])

    def test_clean_control_converges_round1(self):
        _patch({})
        nl.generate_critic_nag = lambda thought, rules: "NO_OBJECTIONS"
        res = nl.run_nagloop("prompt")
        self.assertEqual(res["resolution"], "converged")
        self.assertEqual(res["rounds_used"], 1)

    def test_stylistic_only_converges_no_thinker(self):
        _patch({})
        nl.generate_critic_nag = lambda thought, rules: "[STYLISTIC] rename x"
        res = nl.run_nagloop("prompt")
        self.assertEqual(res["resolution"], "converged")
        self.assertEqual(res["rounds_used"], 1)
        self.assertEqual(res["notes"], ["[STYLISTIC] rename x"])

    def test_moderate_round2_below_floor_is_nonblocking(self):
        calls = {"n": 0}
        def nag(thought, rules):
            calls["n"] += 1
            return "[CRITICAL] serious" if calls["n"] == 1 else "[MODERATE] minor perf"
        _patch({"thinker": lambda t, o, p: "VERDICT: CRITIC_WINS"})
        nl.generate_critic_nag = nag
        res = nl.run_nagloop("prompt")
        self.assertEqual(res["resolution"], "converged")
        self.assertEqual(res["rounds_used"], 2)
        self.assertEqual(res["severity_mix"], {"CRITICAL": 1, "MODERATE": 1, "STYLISTIC": 0})

    def test_checkable_failure_terminates_via_total_cap(self):
        _patch({
            "classify": lambda proof: ("static", "code"),
            "verify": lambda ct, c: (False, "bandit found issues"),
        })
        nl.generate_critic_nag = lambda thought, rules: "[CRITICAL] injection risk"
        res = nl.run_nagloop("prompt")
        self.assertEqual(res["resolution"], "forced_stop")
        self.assertEqual(res["rounds_used"], 5)  # MAX_TOTAL_ROUNDS safety net

    def test_training_log_only_converged_blocking(self):
        written = []
        def ins_log(*a, **k):
            written.append(k)
        _patch({"ins_log": ins_log,
                "thinker": lambda t, o, p: "VERDICT: CRITIC_WINS"})
        # converged request: round1 CRITICAL -> critic wins -> round2 NO_OBJECTIONS
        calls = {"n": 0}
        def nag(thought, rules):
            calls["n"] += 1
            return "[CRITICAL] serious" if calls["n"] == 1 else "NO_OBJECTIONS"
        nl.generate_critic_nag = nag
        res = nl.run_nagloop("prompt")
        self.assertEqual(res["resolution"], "converged")
        self.assertEqual(len(written), 1)
        self.assertEqual(written[0]["severity"], "CRITICAL")
        self.assertEqual(written[0]["resolution_type"], "converged")

    def test_forced_stop_writes_nothing_to_training_log(self):
        written = []
        def ins_log(*a, **k):
            written.append(k)
        _patch({"ins_log": ins_log,
                "thinker": lambda t, o, p: "VERDICT: CRITIC_WINS"})
        nl.generate_critic_nag = lambda thought, rules: "[CRITICAL] injection risk"
        res = nl.run_nagloop("prompt")
        self.assertEqual(res["resolution"], "forced_stop")
        self.assertEqual(written, [])  # nothing written to training_log

    def test_eval_mode_writes_nothing_to_learning_tables(self):
        os.environ["EVAL_MODE"] = "true"
        written = {"log": [], "rule": [], "run": []}
        def ins_log(*a, **k): written["log"].append(k)
        def ins_rule(*a, **k): written["rule"].append(k)
        def ins_run(*a, **k): written["run"].append(k)
        _patch({"ins_log": ins_log, "ins_rule": ins_rule, "ins_run": ins_run,
                "thinker": lambda t, o, p: "VERDICT: CRITIC_WINS"})
        calls = {"n": 0}
        def nag(thought, rules):
            calls["n"] += 1
            return "[CRITICAL] serious" if calls["n"] == 1 else "NO_OBJECTIONS"
        nl.generate_critic_nag = nag
        res = nl.run_nagloop("prompt")
        self.assertEqual(res["resolution"], "converged")
        self.assertEqual(written, {"log": [], "rule": [], "run": []})


if __name__ == "__main__":
    unittest.main()