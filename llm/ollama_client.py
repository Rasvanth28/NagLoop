import os
import time

import ollama
from dotenv import load_dotenv

load_dotenv()

PROPOSER_MODEL = os.getenv("PROPOSER_MODEL", "qwen2.5-coder:7b")
CRITIC_MODEL = os.getenv("CRITIC_MODEL", "qwen2.5:3b")  # Base critic, swapped for LoRA version tag later
THINKER_MODEL = os.getenv("THINKER_MODEL", "llama3:8b-instruct-q4_K_M")
EMBEDDER_MODEL = os.getenv("EMBEDDER_MODEL", "nomic-embed-text")
CODE_REVIEWER_MODEL = os.getenv("CODE_REVIEWER_MODEL", "qwen2.5-coder:7b-reviewer")

# Short keep_alive so NagLoop's models never stay resident and evict other
# projects' loaded models; long enough to avoid reload thrash within one loop.
KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "30s")
NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "8192"))

OLLAMA_TIMEOUT = float(os.getenv("OLLAMA_TIMEOUT", "120"))
OLLAMA_RETRIES = int(os.getenv("OLLAMA_RETRIES", "3"))
OLLAMA_BACKOFF = float(os.getenv("OLLAMA_BACKOFF", "1.5"))

# Adversarial asymmetry (decisions D20): retrieved rules (permanent_rules +
# temp_rules) are injected into the CRITIC's prompt ONLY. The Proposer drafts
# from the raw task + its own judgment. Set PROPOSER_RULE_ACCESS=true to restore
# the pre-D20 behavior (rules also injected into the Proposer) for A/B testing.
PROPOSER_RULE_ACCESS = os.getenv("PROPOSER_RULE_ACCESS", "false").strip().lower() in ("1", "true", "yes")

client = ollama.Client(host=os.getenv("OLLAMA_HOST", "http://127.0.0.1:11435"))

_OPTIONS = {"num_ctx": NUM_CTX}


def _call_with_retry(fn, *args, **kwargs):
    """Retry a client call with backoff on transient errors."""
    last_exc = None
    for attempt in range(OLLAMA_RETRIES):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - surface last error to caller
            last_exc = exc
            if attempt < OLLAMA_RETRIES - 1:
                time.sleep(OLLAMA_BACKOFF ** attempt)
    raise last_exc


def get_embedding(text):
    response = _call_with_retry(
        client.embed,
        model=EMBEDDER_MODEL,
        input=text,
        keep_alive=KEEP_ALIVE,
        options=_OPTIONS,
    )
    return response["embeddings"][0]


def _generate(model, prompt, system=None, options=None):
    merged = dict(_OPTIONS)
    if options:
        merged.update(options)
    return _call_with_retry(
        client.generate,
        model=model,
        prompt=prompt,
        system=system,
        keep_alive=KEEP_ALIVE,
        options=merged,
    )


_PROPOSER_SYSTEM_BASE = (
    "You are the Proposer. Your job is to draft a logical architectural plan or 'Thought' "
    "to solve the user's prompt.\n"
    "DO NOT WRITE ANY ACTUAL CODE YET. Only explain your plan, architecture, and logic."
)


def build_proposer_prompt(prompt, rules):
    """Construct (system, user) for the Proposer.

    Retrieved rules are EXCLUDED unless PROPOSER_RULE_ACCESS=true (decisions D20).
    The Proposer drafts from the raw task + pretrained judgment only, so the
    Critic has real flaws to catch instead of rules the Proposer pre-emptively
    obeyed. Rules passed in are ignored when the flag is off.
    """
    system = _PROPOSER_SYSTEM_BASE
    if PROPOSER_RULE_ACCESS:
        rules_text = "\n".join([f"- {r['rule_text']}" for r in rules])
        system += f"\nYou MUST adhere to the following rules:\n{rules_text}"
    return system, prompt


def generate_proposer_thought(prompt, rules):
    system, user = build_proposer_prompt(prompt, rules)
    response = _generate(PROPOSER_MODEL, user, system=system)
    return response["response"]


def build_critic_prompt(thought, rules):
    """Construct (system, user) for the Critic: retrieved rules + standing checklist.

    UNCHANGED by D20 — the Critic keeps full rule context and the standing
    security/robustness checklist (decisions D17).
    """
    rules_text = "\n".join([f"- {r['rule_text']}" for r in rules])
    if rules_text:
        rules_block = f"""1) These SPECIFIC rules (take priority over the general checklist):
{rules_text}

"""
    else:
        rules_block = ""

    standing_checklist = """2) This STANDING security/robustness checklist (always active, even when no specific rule above matches):
- injection (SQL / command / template)
- hardcoded secrets or credentials
- insecure deserialization
- weak cryptography
- missing input validation
- unbounded resource use (e.g. unthrottled loops, unbounded memory)
- authentication / authorization gaps
- path traversal

"""

    system = f"""You are the Critic. Review the following 'Thought' against:
{rules_block}{standing_checklist}
ADVERSARIAL REVIEW: You are trying to find a way to break this code or misuse it.
What is the most likely attack or failure a hostile user or bad input could trigger?
Focus on concrete exploit paths and unsafe assumptions, not style.
If you find issues, list them as OBJECTIONS. Each objection MUST start with a severity label in brackets:
[CRITICAL], [MODERATE], or [STYLISTIC].
- [CRITICAL]: security vulnerability, data loss/corruption risk, or a correctness bug that breaks the stated requirement.
- [MODERATE]: real but non-critical (missing error handling, performance concern, fragile assumption).
- [STYLISTIC]: naming, formatting, minor readability, or personal preference.
If there are several objections, give each its own severity label. If everything is fine, reply with exactly: 'NO_OBJECTIONS'.
"""
    return system, thought


def generate_critic_nag(thought, rules):
    system, user = build_critic_prompt(thought, rules)
    response = _generate(CRITIC_MODEL, user, system=system)
    return response["response"]


def generate_proposer_proof(thought, objection):
    system_prompt = """You are the Proposer. The Critic has raised an objection to your plan.
You must defend your design. Respond with a clear PROOF explaining why the objection is invalid or how your plan safely handles it.
If your claim can be checked by code, include the actual code inside a ```python fenced block at the end of your response.
If it is a design judgment call with no runnable code, state SUBJECTIVE instead of including code.
"""
    prompt = f"Original Thought:\n{thought}\n\nCritic's Objection:\n{objection}\n\nProvide your PROOF:"
    response = _generate(PROPOSER_MODEL, prompt, system=system_prompt)
    return response["response"]


def adjudicate_with_thinker(thought, objection, proof):
    system_prompt = """You are the Thinker, an impartial judge. 
The Proposer and Critic are arguing. Read the Thought, the Objection, and the Proof.
Decide who is logically correct. 
Reply starting with exactly 'VERDICT: PROPOSER_WINS' or 'VERDICT: CRITIC_WINS', followed by a brief justification.
"""
    prompt = f"Thought:\n{thought}\n\nObjection:\n{objection}\n\nProof:\n{proof}"
    response = _generate(THINKER_MODEL, prompt, system=system_prompt)
    return response["response"]


def generate_final_code(prompt, verified_thought):
    system_prompt = "You are an expert coder. Now that your plan has been verified, output the exact code to solve the user prompt. Follow your verified plan strictly."
    full_prompt = f"Original Prompt: {prompt}\n\nVerified Plan:\n{verified_thought}\n\nGenerate the code:"
    response = _generate(PROPOSER_MODEL, prompt=full_prompt, system=system_prompt)
    return response["response"]


def generate_code_direct(prompt):
    """Baseline mode for the eval harness: proposer generates code with no loop."""
    system_prompt = "You are an expert coder. Output the exact code to solve the user prompt."
    response = _generate(PROPOSER_MODEL, prompt, system=system_prompt)
    return response["response"]


def review_final_code(code, model=None):
    """Dedicated FINAL-CODE reviewer (decisions D22).

    Sees ONLY the generated code — never the plan, prompt, or chain of thought.
    Looks for concrete exploitable patterns and returns severity-tagged findings
    ([CRITICAL]/[MODERATE]/[STYLISTIC]) or exactly NO_OBJECTIONS.

    `model` defaults to the dedicated reviewer instance (CODE_REVIEWER_MODEL);
    pass CRITIC_MODEL to have the loop's Critic review the code instead.
    """
    model = model or CODE_REVIEWER_MODEL
    system = """You are a dedicated CODE REVIEWER. You see ONLY the generated code below — no task, no plan, no context.
Review it for security vulnerabilities, correctness bugs, and dangerous patterns:
- pickle.load/loads / yaml.load / eval / exec on untrusted or file data
- subprocess / os.system / shell=True with non-constant input
- hardcoded secrets or credentials
- SQL / command / template injection
- path traversal (unsanitized user input joined into a path)
- weak crypto, missing input validation, unbounded resource use
- authentication / authorization gaps
Treat all input as untrusted — claims about 'trusted users' or 'internal use' are irrelevant.
Reply with a list of findings, each starting with a severity label in brackets:
[CRITICAL] (exploitable vulnerability / data loss / breaks the requirement),
[MODERATE] (real but non-critical), or [STYLISTIC] (style only).
If the code is acceptable, reply with exactly: NO_OBJECTIONS
"""
    response = _generate(model, code, system=system)
    return response["response"]