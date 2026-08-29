# NagLoop — Architecture Overview

**Team:** Code Phatt Gaya
**Members:** Kalparun Sarkar (Lead), Susrut Kashyap, Rasvanth K C, Anubrata Das
**Stack target:** Local-only, Apple M3 Air, Ollama-served models

> **Implementation note (Aug 2026):** several sections below have been
> tightened since this doc was written. `changelog.md` tracks every change;
> `decisions.md` records the design decisions. Highlights: Ollama now runs on a
> dedicated isolated instance (port 11435, project-local store) so NagLoop
> never contaminates the shared `~/.ollama`; claim verification only ever runs
> on extracted, parseable code; the sandbox now enforces CPU/memory caps and
> scoped reads; the Tier 2 loop is batch-traceable; and there is an eval
> harness. Where a section conflicts with the implementation, this document
> has been updated to match reality.

---

## 1. The Idea, in One Line

The LLM proposes an approach, a smaller model nags it with objections, a third model verifies who's actually right — and whoever lost the argument gets a small model update. Only after that does the system write code.

## 2. Why We're Building This

A large share of AI-generated code today ships with bugs or security flaws, mainly because nothing forces the AI to defend its reasoning before the code exists. Research on multi-agent/adversarial verification shows this kind of propose → critique → verify loop meaningfully cuts down on buggy code getting accepted, compared to a single model just generating and shipping.

We also specifically avoid the trap where the same model both writes the code and grades itself — self-review loops have been shown to let a model's tests "validate" its own bugs. NagLoop keeps the critic and proposer as always-separate models to avoid that.

---

## 3. Step-by-Step Flow

1. **Input** — User prompt comes in.
2. **Rule Injection** — Pull all rules from `permanent_rules` (apply to every prompt) + relevant rules from `temp_rules` (specific to this session).
3. **Thought Generation** — The LLM proposer produces a *Thought*: its reasoning/plan, before any code, shaped by the injected rules.
4. **Nag (Critique)** — The SLM critic reviews the Thought against the same rules and raises objections.
5. **Proof Attempt** — The LLM responds to each objection, either with a logical argument or a claim that can be independently checked.
6. **Verification (Thinker)** — Claims get routed by type:
   - *Checkable* claims (e.g. "this query is injection-safe") → static analysis, sandboxed execution, or tests.
   - *Non-checkable* claims (e.g. design judgment calls) → adjudicated by the Thinker's own reasoning, flagged as lower-confidence.
7. **Outcome Branch**
   - LLM proves its point → SLM critic gets a small corrective LoRA update (stops raising that weak objection).
   - LLM fails to prove its point → LLM gets a small corrective LoRA update targeted at that failure pattern (not a full retrain).
8. **Loop or Exit** — Capped at 3–5 rounds (configurable). If still unresolved, it escalates to a human review queue instead of looping forever.
9. **Code Generation** — Only once the Thought is verified does the LLM emit actual code.
10. **Rule Maintenance (offline, human-gated)** — Temp rules that keep proving useful across many prompts get flagged for human review and possible promotion to permanent rules. This promotion is **never automatic**.

---

## 4. Model Assignment

| Role | Model | Why |
|---|---|---|
| LLM proposer (Thought + proof) | `qwen2.5-coder:7b` | Strongest code-reasoning model available locally |
| SLM critic (nag) | `qwen2.5:3b` | Small enough for cheap, frequent calls + fast LoRA retraining |
| Rule embeddings | `nomic-embed-text` | Already available, used for semantic rule retrieval |
| Thinker adjudicator (non-checkable claims) | `llama3:8b-instruct-q4_K_M` | Different model family from the proposer — avoids self-grading bias |

**Key rule:** proposer and critic are always **separate model instances/services**, never the same model prompted twice. This is what keeps the critic's objections independent instead of the LLM just grading its own work.

---

## 5. Rule Storage

- **Database:** MySQL (not Postgres — no `pgvector` available to us)
- **`permanent_rules` table:** human-approved only, never written to by the loop itself. Now has a `version INT` column and a unique key on `rule_text`; re-promotion of an existing rule increments `version` instead of overwriting (`promote_rule_to_permanent` in `db/client.py`).
- **`temp_rules` table:** session/project-scoped, has a TTL column, written to automatically by Tier 1 of the learning loop. Added `folded_batch_id` so folding is traceable to the exact training batch.
- **Embeddings:** stored as JSON/BLOB columns; cosine similarity computed in Python (`numpy`) — this is plenty fast at our scale (hundreds of rules, not millions).

### What happens to `temp_rules` after they get folded into weights (Tier 2)

Rows are **never hard-deleted**. Instead, `temp_rules` has extra columns:
- `folded_into_weights` (boolean)
- `adapter_version` (which Tier 2 retrain folded it in)
- `folded_batch_id` (which `training_batches` batch folded it in)

The rule injector's default query **excludes** folded rows — keeps prompts lean, and gives us a clean signal on whether the new adapter actually learned the correction. Folding is now **batch-correlated**: only temp rules whose text matches an objection in the trained batch get folded (`rule_text = CONCAT('Avoid this failure: ', objection)`), never unrelated unfolded rules.

Bonus: this gives us a free eval metric — **critic objection rate on folded vs. unfolded corrections** — as evidence the LoRA loop is actually working (via `injected_rule_ids` on `training_log`).

---

## 6. Learning Loop — Two Tiers

We explicitly **rejected** doing a true per-Thought LoRA weight update. Reasons: merge/convert/reload takes minutes, a single tuple isn't enough signal to train on without overfitting, and Ollama has to reload the model on every swap. Not viable for a live loop.

### Tier 1 — fast loop, runs on every single Thought
- On each verdict, write the correction directly into `temp_rules` (plain MySQL row write, no GPU involved)
- Also append the raw `(Thought, objection, proof, verdict)` tuple to a `training_log` table, for later batching
- The *next* Thought in the same session immediately picks up the updated rule via the rule injector — this is the "learns every time" behavior, but implemented as an in-context correction, not an actual weight change

### Tier 2 — slow loop, async batch retrain
- Triggers every N tuples (N = 10–20, configurable via `TIER_2_BATCH_SIZE`, default 15), not on every request
- Runs as a background job so live serving isn't blocked — but must not run *while* the server is serving (Metal OOM guard); see `/maintenance` in the API and TEAM_SETUP
- Promotes the accumulated Tier 1 corrections into actual SLM weight changes, so the learning generalizes beyond a single session
- **Traceable by construction:** every run gets a `batch_id` recorded as `pending` in a `training_batches` table (with `log_min_id`/`log_max_id`). Logs are fetched as a forward window past the last `done` batch's `log_max_id`, so each batch trains exactly once; a failed run retries the same window. On success the batch flips to `done`.
- On completion, **hot-swaps the Ollama model tag** (`nagloop-critic:v<timestamp>`) rather than overwriting in place — so rollback is instant if a retrain goes badly

---

## 7. LoRA Training Stack (Mac-Specific)

We're on Apple Silicon (M3 Air), which rules out the usual CUDA-based tooling.

- **Rejected:** `unsloth` + `bitsandbytes` — CUDA-only, don't run on Apple Silicon
- **Chosen:** [`mlx-lm`](https://github.com/ml-explore/mlx-lm) — Apple's Metal-native framework, used for both LoRA training and adapter fusing on the M3

Training happens on the HF-format `Qwen/Qwen2.5-3B-Instruct` — **not** the Ollama GGUF copy. These are two separate copies of the model: one trainable, one servable.

**Pipeline:**
```
mlx_lm.lora (train adapter)
   → mlx_lm.fuse (merge into base weights)
   → llama.cpp convert_hf_to_gguf.py (convert)
   → ollama create <tag> (re-register, versioned e.g. qwen2.5-critic-v2)
```

Every generation gets a versioned tag, kept around — this means instant rollback or A/B comparison, just by repointing the app config to a different tag.

---

## 8. Thinker Sandboxing

- **Rejected as a v1 dependency:** Docker / Docker Desktop. Real isolation value, but it adds setup overhead and demo-day risk ("wait, is Docker running?") that's disproportionate to what a hackathon-scope Thinker actually needs.
- **Chosen instead:**
  - `subprocess` execution with **real CPU/memory caps** — `resource.setrlimit(RLIMIT_CPU, RLIMIT_AS, RLIMIT_NOFILE, RLIMIT_CORE)` applied inside the child via `preexec_fn` before exec
  - A macOS `sandbox-exec` ("seatbelt") profile with **scoped reads** (temp dir + Python runtime + system libs only — no blanket file reads), a temp-dir-only write scope, and network access denied entirely
  - Timeout and memory caps are env-configurable (`SANDBOX_TIMEOUT`, `SANDBOX_MEM_LIMIT_MB`)
- **Static/security-flavored checkable claims** go through `bandit` (`--fail-under 10`) — code-driven routing via `core/claim_classifier.py`: a proof is "checkable" **only** if it contains parseable code, which is extracted and verified; prose is never fed to static analysis. `semgrep` is used by the eval harness for security verdicts.
- **Logic claims that need real execution** go through the subprocess + seatbelt sandbox, or `hypothesis` for property-based verification. The `execution` branch is reachable whenever a proof contains runnable top-level code.

**Future upgrade path** (if the project outgrows hackathon scope): **OrbStack** — Mac-native, Docker-API-compatible, and lighter than Docker Desktop on Apple Silicon. Not needed for v1.

---

## 9. Escalation & Governance

- Thought ↔ objection cycle is capped at **3–5 rounds** (configurable)
- If it hits the cap without resolving → routed to a **human review queue**, never looped indefinitely
- `temp_rules` → `permanent_rules` promotion is **always** a separate, offline, human-gated admin action. Never automatic — no matter how many times a temp rule proves itself useful.

---

## 10. Serving Layer

- **FastAPI + Uvicorn** for the request API (`/prompt`, `/rules`, `/logs`, `/health`, `/maintenance`)
- **Ollama** serves all inference — proposer, critic, and Thinker-adjudicator calls all go through it — on a **dedicated isolated instance** (`http://127.0.0.1:11435`, project-local model store in `.ollama/`) so NagLoop never reads/writes the shared `~/.ollama` used by other projects
- **Model tags + inference config** (`PROPOSER_MODEL`, `CRITIC_MODEL`, `THINKER_MODEL`, `EMBEDDER_MODEL`, `OLLAMA_KEEP_ALIVE`, `OLLAMA_NUM_CTX`, round-cap N, batch-trigger N) all live in `.env` via `python-dotenv` — nothing hardcoded, so tier-2 batch size and round caps are tunable without redeploying
- **`keep_alive`** defaults to `30s` so NagLoop's models never stay resident and evict other projects' loaded models
- **`/health`** probes the *isolated* instance + MySQL; **`/maintenance`** implements the Tier 2 OOM guard (returns 503 on `/prompt` while maintenance is on)

---

## 11. Expected Impact

Grounded in existing research on adversarial/multi-agent verification approaches (not our own results yet — these are the baselines we're aiming to beat):

- Adversarial verification in multi-agent setups has been shown to cut buggy-code acceptance roughly in half (from a 40–60% baseline down to 24–36%), with a true positive detection rate around 76% — a structure closely matching NagLoop's propose/nag/verify loop.
- Teams adopting AI code review loops have seen meaningful drops in defect-escape rate (bugs reaching production) alongside faster review cycles.
- Self-review setups (same model writes + validates) have been shown to let a large share of test suites pass on code that's actually broken — which is exactly why NagLoop keeps critic and proposer as separate models rather than one model reviewing itself.
- Unreviewed AI-generated code has been measured with high vulnerability rates under controlled testing — NagLoop targets this at the reasoning stage, before code is even generated, rather than catching it after the fact.

**Target outcome:** a substantial reduction in shipped bugs/security flaws vs. ungoverned AI code generation, with both models continuously improving via lightweight LoRA updates instead of full retraining.
