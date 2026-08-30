# NagLoop — Current Architecture (living document)

> This file reflects the **current** state of the system. It is updated on every
> architecture change (no history is kept here — see `changelog.md` for past
> changes, `decisions.md` for design rationale).

## Purpose

NagLoop is a local multi-agent system that enforces adversarial verification before
generating code. A Proposer drafts a plan, a Critic nags it (with a red-team mindset
and injected rules), a Thinker adjudicates unresolved judgment calls, and only after
the plan is verified does the system emit code. The Proposer and Critic are always
separate models.

## Roles & models (current)

| Role | Model | What it does |
|---|---|---|
| Proposer | `qwen2.5-coder:7b` | Drafts the plan/thought, defends objections with proofs, generates final code |
| Critic | `llama3:8b-instruct-q4_K_M` | Severity-tagged review with red-team framing + retrieved rules + **concrete dangerous-pattern checklist**; reviews the **final code** too (fix 3) |
| Thinker | `qwen2.5:3b` | Adjudicates non-checkable claims (binary `PROPOSER_WINS` / `CRITIC_WINS`) |
| Embedder | `nomic-embed-text` | Embeds prompts/rules for similarity-based rule retrieval |

## Loop flow

1. **Rule retrieval** — embed the prompt, fetch the top-`RULE_TOP_K` (8) rules from
   `permanent_rules` + unfolded `temp_rules` by cosine similarity.
2. **Proposer drafts a thought** — from the raw prompt + its own judgment only
   (`PROPOSER_RULE_ACCESS=false`; retrieved rules are NOT injected into the Proposer).
3. **Critic reviews** — with red-team adversarial framing
   (*"find a way to break this…"*), the retrieved rules (priority), and a **concrete
   dangerous-pattern checklist**. Returns severity-tagged objections
   (`[CRITICAL]/[MODERATE]/[STYLISTIC]`) or `NO_OBJECTIONS`.
4. **Severity floor** — round 1: CRITICAL or MODERATE trigger a Thinker round;
   rounds 2+: CRITICAL only. Below-floor objections are non-blocking (STYLISTIC ones
   surface as notes).
5. **Verification (short-circuit)** — code-driven: if the *proof* contains parseable
   code, run static analysis (Bandit) or sandboxed execution; otherwise, if the
   **Critic's objection itself** contains checkable code, run that through static
   analysis too and **skip the Thinker** (deterministic tool answers, one less model
   call). Only code-free judgment calls reach the Thinker.
6. **Verdict** — `PROPOSER_WINS` → converged; `CRITIC_WINS` → write a temp rule
   (Tier 1) and have the Proposer revise the thought.
7. **Caps** — `MAX_THINKER_ROUNDS=2` (Thinker adjudications), `MAX_TOTAL_ROUNDS=4`
   (safety net). At a cap → **forced stop**, proceed to code generation.
8. **Code generation** — final code is emitted, then **reviewed by the Critic**
   (`generate_code_review`, `ENABLE_CODE_REVIEW=true`): if CRITICAL findings are
   found, one fix pass runs and the code is re-reviewed. Result includes
   `code_review_resolution` (`code_review_passed` / `_passed_after_fix` / `_failed`).
9. **Return** — `{code, resolution: converged|forced_stop, rounds_used, severity_mix, notes, code_review, code_review_resolution}`.

## Severity model

- `CRITICAL` — security vulnerability, data loss/corruption, or a correctness bug that breaks the requirement.
- `MODERATE` — real but non-critical (missing error handling, performance, fragile assumption).
- `STYLISTIC` — naming/formatting/readability; non-blocking.

## Critic checklist (fix 2)

The Critic's standing checklist is **concrete patterns**, not abstract categories:
unsafe `pickle.load`/`yaml.load`/`eval`/`exec`; `shell=True` / `os.system` on non-constant input;
hardcoded secrets; SQL via string interpolation; path traversal; weak crypto/password hashing;
missing input validation; unbounded resource use; authz gaps; concurrent writes without locking.

## Rule storage & injection

- **`permanent_rules`** — **81 rules**: 75 Bandit-derived + 6 custom (C001–C006: path traversal, unsafe deserialization, shell injection, hardcoded secrets, SQL injection, weak password hashing). Versioned upsert, unique `rule_text`.
- **`temp_rules`** — Tier 1 corrections, 7-day TTL, `folded_into_weights`/`adapter_version`/`folded_batch_id`.
- **Injection** — Critic-only (Proposer never sees retrieved rules), `RULE_TOP_K=8`.
- **temp → permanent promotion** — manual / human-gated only. Never automatic: nothing in the loop, API, or Tier 2 calls `promote_rule_to_permanent()` (which exists in `db/client.py` as a versioned upsert, currently only used by `scripts/seed_rules.py`). A temp rule's normal lifecycle is: injected until expired (TTL) or **folded into the Critic's weights** by Tier 2 — not promoted.

## Learning / Tier 2

- **`training_log`** — written only for **converged** requests with CRITICAL/MODERATE
  objections (write-time filter; forced stops excluded).
- **`training_batches`** — forward-window bookmark + `batch_id`; `tier2_trainer.py`
  fetches `source='live'` rows past the last done batch.
- **`loop_runs`** — per-request outcome tracker (converged/forced_stop, rounds, severity mix)
  feeding `scripts/report_diagnostics.py`.

## Ollama isolation & serving (two persistent instances)

- **Two dedicated Ollama servers**, each with a project-local store (`.ollama/`,
  gitignored); the shared `~/.ollama` used by other projects is never touched:
  - **Big (7b/8b family)** at `127.0.0.1:11435` — serves the **Proposer + Critic**.
  - **Small (3b family)** at `127.0.0.1:11436` — serves the **Thinker + Embedder**.
- Each server (`OLLAMA_MAX_LOADED_MODELS=2`, `OLLAMA_KEEP_ALIVE=10m`) keeps its family
  resident so the loop never evicts or reloads a model mid-run across families; the
  runtime cost is paid once, not on every role-switch.
- `scripts/import_models.sh` imports models locally via hard-linked blobs (no download);
  `scripts/setup_models.sh` prefers local import, falls back to `ollama pull`.
- All Tier-2 `ollama create` targets the isolated instances.

## Verification & sandbox

- Static: Bandit on **extracted code** only (never prose). Semgrep used by the eval harness.
- Execution: macOS `sandbox-exec` seatbelt — denies `/Users` reads, denies network,
  writes scoped to a temp dir, CPU/rlimits applied, runs the base interpreter in
  isolated mode (`-I`).

## API

- `POST /prompt`, `GET /rules`, `GET /logs`, `GET /health` (checks both Ollama
  instances + MySQL), `GET|POST /maintenance` (Tier-2 OOM guard — maintenance mode
  makes `/prompt` return 503).
- **Chat GUI** — `GET /` serves a ChatGPT-style page (`api/static/index.html`):
  - `POST /chat` starts the loop as a background job (returns `job_id` immediately).
  - `GET /chat/{job_id}/stream` — Server-Sent Events: live loop status
    (THOUGHT/CRITIC/PROOF/THINKER/CODE_REVIEW/FINAL_CODE + status/interrupts), then the result.
  - `GET /chats` — chat history (persisted in `chat_history`) for the **left-hand
    history panel**; clicking an entry reloads that conversation; "New chat" resets.
  - Welcome shows rotating vibe phrases (e.g. "Gotta Vibe Them All", "Ride the Vibe"),
    fades on first submit; typing indicator; collapsible chain-of-thought cards
    (plain-text labels); final code + resolution/severity meta. Themes: dark rose
    (night) / light corn silk, toggled with an emoji-labeled button.

## Auto Tier-2 LoRA trigger

- After every `TIER_2_AUTO_EVERY` (default 5) completed chats, the API spawns a
  background thread running `learning/tier2_trainer.py`'s `run_tier2_pipeline()`
  (batch LoRA on the Critic base `Qwen/Qwen2.5-3B-Instruct`). Resumable: a failed
  batch stays `pending` and retries the same window; a non-blocking lock prevents
  overlapping trainings; `TIER_2_AUTO_EVERY=0` disables auto-triggering.

## Tier-2 pipeline readiness

- Pipeline code is **functional and smoke-verified through training + fuse**
  (`mlx_lm.lora` trains: loss ~6.7, 0.22% trainable params; `mlx_lm.fuse` produces
  the merged safetensors dir). Fixes made along the way: repo path on `sys.path`;
  venv-aware tool lookup; **MLX + anaconda MPICH SIGABRT workaround**
  (`MLX_MPI_LIBNAME` pointed at a non-existent lib so mlx runs single-process);
  `ollama create` via the CLI with an explicit `OLLAMA_HOST` (the python client's
  `files` API returns 400).
- **Blocker:** the HF base model (`models/Qwen2.5-3B-Instruct`, ~5.9 GB) is being
  re-downloaded (first download produced hollow/sparse files when the disk was
  100% full — writes silently failed; the script's completion check now gates on
  the weight shards). The final smoke (fuse → `ollama create nagloop-critic:v<ts>`
  → fold → bookmark) waits on it.

## Current status / what's left

**Working:** full adversarial loop (red-team 8B Critic, severity floors, Thinker
short-circuit, final-code review), two-instance Ollama serving, rule isolation,
81 seeded rules, chat GUI with live chain-of-thought streaming + persisted history,
auto Tier-2 trigger (fires but no-ops until the base model is ready), eval harness,
diagnostics.

**In progress:** HF base model download for MLX training (~0.7 MB/s, ETA hours;
resumable, `scripts/download_critic_base.sh`).

**Remaining:**
1. Finish base-model download, then complete the Tier-2 smoke run end-to-end.
2. Critic A/B via eval (`--critic-ab qwen2.5:3b nagloop-critic:v<ts>`) — promote
   the trained tag only if precision/recall improves on unseen prompts.
3. Set `CRITIC_MODEL` to the promoted tag; monitor `report_diagnostics.py`.
4. Optional: speed tuning (`ENABLE_CODE_REVIEW=false`, all-3B config), Windows/GPU port.

## Evaluation

- `eval/` package: `correctness` / `security` / `rules` datasets, `baseline` vs `nagloop`
  modes, critic A/B, interactive `--label`, and `scripts/report_diagnostics.py` for
  rounds/severity diagnostics.
- `EVAL_MODE=true` — eval runs write **nothing** to `training_log` / `temp_rules` / `loop_runs`.

## Config (`.env`)

`OLLAMA_HOST_BIG=http://127.0.0.1:11435`, `OLLAMA_HOST_SMALL=http://127.0.0.1:11436`,
model tags (`PROPOSER_MODEL`, `CRITIC_MODEL=llama3:8b-instruct-q4_K_M`,
`THINKER_MODEL`, `EMBEDDER_MODEL`), `OLLAMA_KEEP_ALIVE=10m`, `OLLAMA_NUM_CTX=4096`
(rule lines are truncated to ~140 chars so prompts fit the smaller window),
`MAX_THINKER_ROUNDS=2`, `MAX_TOTAL_ROUNDS=4`, `RULE_TOP_K=8`, `ENABLE_CODE_REVIEW=true`,
`TEMP_RULE_TTL_DAYS=7`, `TIER_2_BATCH_SIZE`, `TIER_2_MIN_LOGS`, `SANDBOX_*`,
`PROPOSER_RULE_ACCESS=false`, `EVAL_MODE=false`.

## Key scripts

- `scripts/serve_ollama.sh` — starts **both** isolated Ollama instances (big + small, idempotent)
- `scripts/setup_models.sh` / `scripts/import_models.sh` — model prep (local-first)
- `scripts/seed_rules.py` — seed `permanent_rules` from Bandit (+ best-effort Semgrep)
- `scripts/chat.sh` — terminal prompt runner (streams the full chain of thought)
- `scripts/report_diagnostics.py` — loop diagnostics
- `scripts/verify_proposer_isolation.py` — rule-isolation check
- `scripts/download_critic_base.sh` — resumable HF base-model download for MLX training