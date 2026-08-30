import os
import re

from llm.ollama_client import (
    get_embedding,
    generate_proposer_thought,
    generate_critic_nag,
    generate_proposer_proof,
    adjudicate_with_thinker,
    generate_final_code,
    generate_code_review,
)
from db.client import (
    get_relevant_rules,
    insert_training_log,
    insert_temp_rule,
    insert_loop_run,
)
from core.sandbox import verify_checkable_claim
from core.claim_classifier import classify_claim

# Round caps (decisions D17). MAX_THINKER_ROUNDS bounds Thinker adjudications;
# MAX_TOTAL_ROUNDS is a safety net so the loop ALWAYS terminates (e.g. when a
# checkable claim keeps failing static analysis without consuming Thinker rounds).
MAX_THINKER_ROUNDS = int(os.getenv("MAX_THINKER_ROUNDS", "2"))
MAX_TOTAL_ROUNDS = int(os.getenv("MAX_TOTAL_ROUNDS", "4"))
VERBOSE = os.getenv("VERBOSE", "false").strip().lower() in ("1", "true", "yes")
# Critic improvement fix 3: review the FINAL CODE artifact (not just the plan).
ENABLE_CODE_REVIEW = os.getenv("ENABLE_CODE_REVIEW", "true").strip().lower() in ("1", "true", "yes")

SEVERITY_RANK = {"CRITICAL": 3, "MODERATE": 2, "STYLISTIC": 1}
_SEV_RE = re.compile(r"\[?(CRITICAL|MODERATE|STYLISTIC)\]?", re.IGNORECASE)


def _v(label, text, emit=None):
    if VERBOSE:
        print(f"\n[NAGLOOP:{label}]\n{text}\n")
    if emit:
        emit(label, text)


def _eval_mode():
    return os.getenv("EVAL_MODE", "false").strip().lower() in ("1", "true", "yes")


def parse_critic_response(text):
    """Extract the highest severity from a Critic objection.

    Returns (severity, None) or (None, None) for NO_OBJECTIONS. An objection
    with no severity label defaults to MODERATE (decisions D17).
    """
    if "NO_OBJECTIONS" in text:
        return None, None
    labels = [m.group(1).upper() for m in _SEV_RE.finditer(text)]
    if not labels:
        return "MODERATE", text
    return max(labels, key=lambda s: SEVERITY_RANK[s]), text


def severity_floor(round_num):
    """Escalating threshold (decisions D17): round 1 allows CRITICAL or MODERATE
    to trigger a Thinker round; rounds 2+ only CRITICAL."""
    return "MODERATE" if round_num == 1 else "CRITICAL"


def run_nagloop(prompt, on_round=None, emit=None):
    def st(msg):
        print(msg)
        if emit:
            emit("status", msg)

    st(f"[NAGLOOP] Starting loop for prompt: {prompt[:50]}...")

    eval_mode = _eval_mode()

    # 1. Rule Retrieval
    prompt_embedding = get_embedding(prompt)
    rules = get_relevant_rules(prompt_embedding)
    injected_rule_ids = [r["id"] for r in rules]
    st(f"[NAGLOOP] Retrieved {len(rules)} relevant rules.")

    # 2. Proposer generates thought
    thought = generate_proposer_thought(prompt, rules)
    _v("THOUGHT (Proposer)", thought, emit)
    st("[NAGLOOP] Proposer drafted initial Thought.")

    thinker_rounds = 0
    iterations = 0
    resolution_type = "converged"
    notes = []
    severity_mix = {"CRITICAL": 0, "MODERATE": 0, "STYLISTIC": 0}
    pending_logs = []

    while True:
        iterations += 1
        st(f"\n--- Iteration {iterations} ---")

        # 3. Critic reviews (standing checklist + retrieved rules, severity-tagged)
        objection = generate_critic_nag(thought, rules)
        _v("CRITIC (nag)", objection, emit)

        if "NO_OBJECTIONS" in objection.strip():
            st("[NAGLOOP] Critic approved the Thought. Converged.")
            if on_round:
                on_round(round_num=iterations, objection=objection, claim_type=None,
                         verdict="APPROVED", severity=None)
            break

        max_sev, _full = parse_critic_response(objection)
        severity_mix[max_sev] += 1

        # 3a. Severity floor: below the round's threshold => non-blocking.
        next_round = thinker_rounds + 1
        floor = severity_floor(next_round)
        if SEVERITY_RANK[max_sev] < SEVERITY_RANK[floor]:
            st(f"[NAGLOOP] Objection {max_sev} below round-{next_round} floor ({floor}); "
                  "treated as non-blocking. Converged.")
            if max_sev == "STYLISTIC":
                notes.append(objection.strip())
            if on_round:
                on_round(round_num=iterations, objection=objection, claim_type=None,
                         verdict="NON_BLOCKING", severity=max_sev)
            break

        st(f"[NAGLOOP] Objection {max_sev} meets round-{next_round} floor; verifying.")

        # 4. Proposer attempts to prove
        proof = generate_proposer_proof(thought, objection)
        _v("PROOF (Proposer)", proof, emit)
        st("[NAGLOOP] Proposer generated Proof.")

        # 5. Verification — code-driven routing (decisions D4).
        claim_type, claim_code = classify_claim(proof)

        if claim_code is not None:
            st(f"[NAGLOOP] Routing to verification ({claim_type}) for checkable claim...")
            passed, msg = verify_checkable_claim(claim_type, claim_code)
            verdict = "PROPOSER_WINS" if passed else "CRITIC_WINS"
        else:
            # Short-circuit: if the CRITIC's objection itself contains checkable
            # code, a deterministic tool can answer — skip the Thinker (one less
            # model call). Static-analysis pass => objection's example is clean
            # (PROPOSER_WINS); fail => flaw confirmed (CRITIC_WINS).
            obj_type, obj_code = classify_claim(objection)
            if obj_code is not None:
                st(f"[NAGLOOP] Objection contains checkable code ({obj_type}); "
                      "verifying directly, Thinker skipped.")
                passed, msg = verify_checkable_claim(obj_type, obj_code)
                verdict = "PROPOSER_WINS" if passed else "CRITIC_WINS"
                claim_type = f"obj-{obj_type}"
            else:
                thinker_rounds += 1
                st(f"[NAGLOOP] Thinker round {thinker_rounds}/{MAX_THINKER_ROUNDS} "
                      "(judgment call, LOW_CONFIDENCE).")
                adjudication = adjudicate_with_thinker(thought, objection, proof)
                _v("THINKER (adjudication)", adjudication, emit)
                verdict = "PROPOSER_WINS" if "PROPOSER_WINS" in adjudication else "CRITIC_WINS"

        st(f"[NAGLOOP] Verdict: {verdict}")
        pending_logs.append((thought, objection, proof, verdict, claim_type, max_sev))
        if on_round:
            on_round(round_num=iterations, objection=objection, claim_type=claim_type,
                     verdict=verdict, severity=max_sev)

        if "CRITIC_WINS" in verdict:
            # 3b. Round cap: force resolution (proceed to codegen) once caps hit.
            if thinker_rounds >= MAX_THINKER_ROUNDS or iterations >= MAX_TOTAL_ROUNDS:
                resolution_type = "forced_stop"
                reason = "MAX_THINKER_ROUNDS" if thinker_rounds >= MAX_THINKER_ROUNDS else "MAX_TOTAL_ROUNDS"
                st(f"[NAGLOOP] Forced stop after {iterations} iteration(s) / "
                      f"{thinker_rounds} Thinker round(s) ({reason}). Proceeding to code generation.")
                break

            # Tier 1: teach the Proposer from a valid objection (not on forced stop).
            if not eval_mode:
                new_rule = f"Avoid this failure: {objection}"
                new_emb = get_embedding(new_rule)
                insert_temp_rule(new_rule, new_emb)

            # Ask Proposer to rewrite the thought considering the failure
            thought = generate_proposer_thought(
                prompt + f"\n\nUPDATE: Avoid this previous flaw: {objection}", rules
            )
            _v("THOUGHT (Proposer, revised)", thought, emit)
        else:
            st("[NAGLOOP] Proposer won; converged.")
            break

    # 5a. training_log: ONLY converged, blocking (CRITICAL/MODERATE) rounds, live only.
    #     Write-time filtering keeps tier2_trainer.py's fetch unchanged (decisions D17).
    if resolution_type == "converged" and not eval_mode:
        for (t, o, p, v, ct, sev) in pending_logs:
            insert_training_log(
                t, o, p, v,
                claim_type=ct,
                source="live",
                injected_rule_ids=injected_rule_ids,
                severity=sev,
                resolution_type="converged",
            )
        st(f"[NAGLOOP] Wrote {len(pending_logs)} blocking round(s) to training_log.")

    # 4b. Per-request outcome tracker (diagnostics); suppressed in eval mode.
    if not eval_mode:
        insert_loop_run(prompt, resolution_type, iterations, severity_mix)

    # 6. Code Generation — reached for BOTH converged and forced_stop.
    st("\n[NAGLOOP] Generating final code...")
    code = generate_final_code(prompt, thought)
    _v("FINAL_CODE", code, emit)

    # 6a. Final-code review (fix 3): the Critic reviews the SHIPPED artifact.
    code_review = None
    code_review_resolution = "code_review_disabled"
    if ENABLE_CODE_REVIEW:
        review = generate_code_review(code, rules)
        _v("CODE_REVIEW", review, emit)
        if "[CRITICAL]" in review:
            st("[NAGLOOP] Code review found CRITICAL issues; regenerating with feedback.")
            fixed = generate_final_code(
                prompt + f"\n\nA code reviewer found these issues in the generated code. Fix them:\n{review}",
                thought,
            )
            _v("FINAL_CODE (fixed)", fixed, emit)
            review2 = generate_code_review(fixed, rules)
            _v("CODE_REVIEW (after fix)", review2, emit)
            if "[CRITICAL]" in review2:
                code_review_resolution = "code_review_failed"
            else:
                code_review_resolution = "code_review_passed_after_fix"
                code = fixed
            code_review = f"BEFORE:\n{review}\n\nAFTER FIX:\n{review2}"
        else:
            code_review_resolution = "code_review_passed"
            code_review = review

    if notes:
        st(f"[NAGLOOP] Non-blocking notes: {notes}")

    return {
        "code": code,
        "resolution": resolution_type,
        "rounds_used": iterations,
        "severity_mix": severity_mix,
        "notes": notes,
        "code_review": code_review,
        "code_review_resolution": code_review_resolution,
    }


if __name__ == "__main__":
    # Test execution
    res = run_nagloop("Write a function to connect to MySQL and execute a raw SQL string from user input.")
    print("\n--- FINAL OUTPUT ---")
    print(res["code"])
    print("resolution:", res["resolution"])