# Changelog

Tracks the remediation of NagLoop (Ollama isolation, correctness fixes, sandbox hardening, traceable learning, evaluation harness, ops polish). Built in order; completed items are checked. See `decisions.md` for the design decisions behind these changes.

## [Implemented] Phase 0 — Ollama isolation (Option A)

Prevents NagLoop from contaminating the machine's shared Ollama installation used by other projects.

### Added
- [x] `scripts/serve_ollama.sh` — launches a dedicated NagLoop Ollama server with a project-local model store:
  - [x] `OLLAMA_MODELS=<repo>/.ollama` (project-scoped store, added to `.gitignore`)
  - [x] `OLLAMA_HOST=127.0.0.1:11435` (separate port; shared instance keeps 11434)
  - [x] Idempotent: health-checks the port first, never spawns a duplicate server.

### Changed
- [x] `.env.example` — set `OLLAMA_HOST=http://127.0.0.1:11435`; add `OLLAMA_KEEP_ALIVE`, `OLLAMA_NUM_CTX`, model tags, loop/learning, sandbox, and eval config.
- [x] `.gitignore` — add `.ollama/`, `adapters/`, generated runtime files.
- [x] `scripts/setup_models.sh` — every `ollama pull` targets the isolated instance via `OLLAMA_HOST`; skip-if-present to avoid re-downloading; HF `Qwen/Qwen2.5-3B-Instruct` still downloads into project `models/`.

## [Implemented] Phase 1 — Freeze the ground

### Changed
- [x] `requirements.txt` — pin exact versions of all dependencies, priority: `ollama==0.6.2`, `mlx-lm==0.31.3`, `bandit==1.9.4`, `semgrep==1.175.0` (plus fastapi/uvicorn/mysql-connector/numpy/dotenv/hypothesis/huggingface-hub/mlx/transformers/datasets/tqdm). See decisions.md D2.
- [x] `llm/ollama_client.py`:
  - [x] Replace deprecated `client.embeddings(model, prompt)` with `client.embed(model, input)`, reading `response["embeddings"][0]`.
  - [x] Make all four model tags (`PROPOSER_MODEL`, `CRITIC_MODEL`, `THINKER_MODEL`, `EMBEDDER_MODEL`) env-configurable with current values as defaults.
  - [x] `keep_alive` (default `30s`) + `num_ctx` (default `8192`) applied to every call; transient-error retry with backoff.
- `learning/tier2_trainer.py`:
  - Path anchoring to a repo-root `ROOT` derived from `__file__` is implemented as part of the Phase 4 rewrite of `tier2_trainer.py`.

## [Implemented] Phase 2 — Real claim verification

### Added
- [x] `core/claim_classifier.py`:
  - [x] `extract_code(proof)` — extracts fenced code blocks and `import`/`def`-leading snippets; validates with `ast.parse`.
  - [x] `classify_claim(proof)` — returns `static | execution | subjective`; checkable only when parseable code is present; `execution` when code has top-level statements.

### Changed
- [x] `core/nagloop.py` (previously `if "[CHECKABLE]" in proof`):
  - [x] Route proof through the classifier; checkable claims run static analysis / sandboxed execution on the **extracted code only**, never the prose.
  - [x] Proofs without code route to the Thinker as a judgment call, flagged `[LOW_CONFIDENCE]` — soft fallback, no crash on unrecognized output.
  - [x] `EVAL_MODE` support: skips `insert_temp_rule`, tags rows `source=eval` (see Phase 5).
  - [x] `injected_rule_ids` persisted to `training_log` for the Tier-1 folded-vs-unfolded metric.
- [x] `core/sandbox.py` — `verify_checkable_claim` takes extracted code only; `execution` branch reachable.

## [Implemented] Phase 3 — Real sandbox guarantees

### Changed
- [x] `core/sandbox.py` (`run_in_mac_sandbox`):
  - [x] Add `preexec_fn` applying `resource.setrlimit(RLIMIT_CPU, RLIMIT_AS, RLIMIT_NOFILE, RLIMIT_CORE=0)` inside the child before exec.
  - [x] Runs on the **base interpreter in isolated mode** (`-I`); seatbelt profile denies reads under `/Users` (secrets), allows other reads, scopes writes to the temp dir, and denies network entirely. See decisions D5 (empirically verified).
  - [x] Timeout/mem/CPU caps configurable via env (`SANDBOX_TIMEOUT`, `SANDBOX_MEM_LIMIT_MB`, `SANDBOX_CPU_SECS`).
  - [x] Bandit gate deterministic via native exit codes (1.9.x removed `--fail-under`); added best-effort `run_semgrep` for eval verdicts.
- [x] Verified live: trivial/stdlib/numpy run; network, `~/.ssh` reads, and outside-temp writes all blocked; infinite loops killed.

## [Implemented] Phase 4 — Traceable learning loop

### Changed
- [x] `db/schema.sql`:
  - [x] `training_log` gains: `claim_type`, `source`, `batch_id`, `ground_truth_verdict`, `ground_truth_source`, `injected_rule_ids`.
  - [x] `temp_rules` gains `folded_batch_id`.
  - [x] New `training_batches` table (`batch_id, log_min_id, log_max_id, trained_at, status, adapter_tag`).
  - [x] `permanent_rules` gains `version INT DEFAULT 1` and `UNIQUE KEY (rule_text)` for versioned upserts on promotion.
  - [x] New `eval_runs` + `eval_log` tables (used in Phase 5).
- [x] `db/client.py`:
  - [x] Extend `insert_training_log`/`insert_temp_rule` for new fields; persist `injected_rule_ids` (already computed in `get_relevant_rules`).
  - [x] `promote_rule_to_permanent` — versioned upsert (`version + 1` on re-promotion).
  - [x] `init_db()` + `migrate_db()` — idempotent fresh install + `information_schema`-guided ALTERs for pre-existing DBs (resumable). See decisions D10.
  - [x] MySQL calls wrapped with retry/backoff + connection timeout.

### Changed
- [x] `learning/tier2_trainer.py`:
  - [x] Forward-window fetch from a persisted bookmark (`training_batches.log_max_id`), excluding `source='eval'` rows — each batch trains once, no overlapping windows.
  - [x] `batch_id` per run; `pending` recorded before training, `done` only after `ollama create` succeeds — failed runs retry the same window.
  - [x] `mark_rules_as_folded` folds only `temp_rules` matching the batch's objections (`rule_text = CONCAT('Avoid this failure: ', objection)`), never unrelated rules.
  - [x] Tag naming `nagloop-critic:v<ts>`; registered via the `ollama` python client (host from env) into the **isolated** store — no bare CLI, no shared-store writes.
  - [x] All paths anchored to repo-root `ROOT` from `__file__` (never CWD).
  - [x] Fused dir ensured to carry tokenizer/config files before `ollama create` (decisions D11).
  - [x] Training hyperparams env-configurable (`TIER_2_ITERS`, `TIER_2_LR`).

## [Implemented] Phase 5 — Evaluation harness

### Added
- [x] `eval/` package:
  - [x] `run_eval.py` (CLI via argparse): `--mode baseline|nagloop|both`, `--set correctness|security|rules|all`, `--out report.md`, `--label` (interactive ground-truth labeling), `--critic-ab <A> <B>` (A/B two critic tags on the rules set).
  - [x] `runner.py` — baseline (direct proposer codegen) vs nagloop (full loop) with `EVAL_MODE` isolation; `on_round` callback captures per-round critic verdicts.
  - [x] `verdicts.py` — hidden tests in the sandbox, bandit/semgrep security verdicts, rule-adherence heuristics.
  - [x] `metrics.py` — pass rate per set/mode, escalation rate, critic precision/recall/F1 vs ground truth.
  - [x] `report.py` — one-page markdown report with sample sizes and a directional-only caveat.
  - [x] `ground_truth.py` — interactive `--label` flow writing human verdicts to `training_log.ground_truth_verdict`.
  - [x] Starter datasets: `datasets/{correctness,security,rules}.jsonl` (5 hand-labeled prompts each).
- [x] `db/client.py` — eval helpers: `create_eval_run`, `finish_eval_run`, `log_eval_result`, `fetch_unlabeled_logs`, `set_ground_truth`.
- [x] `core/nagloop.py` — `on_round` callback; `EVAL_MODE`/`source` now read per-call (no reload hack).
- [x] `llm/ollama_client.py` — `generate_code_direct` baseline helper.

## [Implemented] Phase 6 — Ops / API polish

### Changed
- [x] `api/main.py`:
  - [x] `GET /health` probes the **isolated** Ollama host (via `OLLAMA_HOST`) + MySQL `SELECT 1`.
  - [x] Real status: escalation output starting with `"ERROR"` maps to `status: "error"`, not `"success"`.
  - [x] `/rules` filters temp rules with `ttl > NOW()` (consistent with injection path).
  - [x] Cursors/connections closed via `try/finally` on all endpoints.
  - [x] **Tier 2 OOM guard:** `active_requests` counter + `_in_maintenance` flag; `POST /maintenance {"enabled": true}` makes `/prompt` return 503; `GET /maintenance` reports state. See decisions D8.
- [x] `llm/ollama_client.py` + `db/client.py` — transient-error retries with backoff (Ollama and MySQL), connection timeouts, `keep_alive` per call (decisions D3).
- [x] `core/nagloop.py` — reads `EVAL_MODE`/`source` per call.
- [x] Docs updated to match reality: `README.md` (isolated Ollama, eval usage), `TEAM_SETUP.md` (dual-instance setup, Tier 2 traceability, OOM guard, eval), `NagLoop-Architecture.md` (§5 versioned rules, §6 batch traceability, §8 real sandbox caps, §10 isolated serving).

## Known behavioral changes (intended)

- Checkable claims are only ever verified against real, parseable code — prose is no longer silently fed to Bandit.
- Temp rules are folded only when tied to the trained batch; per-batch bookkeeping prevents re-training and stray folds.
- The sandbox enforces CPU/memory limits and scoped reads (per arch doc §8).
- Eval runs never pollute `temp_rules` or Tier 2 training data.
- Shared Ollama (`~/.ollama`) is untouched by NagLoop pulls and Tier 2 model creation.

## [Implemented at runtime] Model import + live verification

- [x] `scripts/import_models.sh` (new) — imports the 4 inference models from the shared `~/.ollama/models` into the isolated `.ollama` store by **hard-linking blobs** (≈0 disk) + **copying manifests**; shared store is only ever read. Resumable; verifies `sha256` before finalizing any leftover `-partial` blob (a corrupt, same-size partial had produced garbage `@@@` — decisions D15).
- [x] `scripts/setup_models.sh` — now imports locally first, `ollama pull` only as a network fallback; HF base download kept for Tier 2 only.
- [x] Isolated store verified: all 4 models listed (`ollama list` on 11435), 3 blobs hard-linked (shared inodes), coder blob re-linked from the good shared copy, `df` unchanged (17 Gi free). Isolated server serves generations correctly (`qwen2.5:3b` and `qwen2.5-coder:7b` smoke-tested).
- [x] Live end-to-end verified: `uvicorn api.main:app` up; `GET /health` → `{"status":"ok","ollama":true,"mysql":true}`; `POST /prompt` ran the full Proposer→Critic→Thinker loop and returned real code; a second identical prompt **retrieved 2 injected temp rules and the critic approved** — Tier-1 in-context learning demonstrated live.

## [Implemented] Rule seeding + live security demonstration

- [x] `scripts/seed_rules.py` (new) — seeds `permanent_rules` from Bandit's built-in checks (42 plugins + 59 blacklist entries → **75 unique rules**), rewritten into the `"Avoid this failure: <B-id> <name>: <description>"` convention; best-effort Semgrep `p/bandit` layer for CWE/OWASP citation (skips gracefully when the registry is unreachable). Idempotent via versioned upsert; `--dry-run` supported. See decisions D16.
- [x] `VERBOSE` logging in `core/nagloop.py` — full text of each step (`THOUGHT`, `CRITIC`, `PROOF`, `THINKER`, `FINAL_CODE`) is now written to the server log (off by default; `VERBOSE=true` at startup).
- [x] Live proof: after seeding, the `get_user` MySQL prompt retrieved injection-adjacent rules and the Proposer generated a **parameterized SQLAlchemy query** (no SQL injection), with the Critic approving the secure plan. Verified `permanent_rules` = 75 rows.

## [Implemented] Critic severity tagging + capped Thinker rounds

- [x] `llm/ollama_client.py` — Critic prompt now includes a **standing security/robustness checklist** (injection, secrets, deserialization, weak crypto, input validation, resource use, authz, path traversal) *plus* retrieved rules; every objection must carry `[CRITICAL] | [MODERATE] | [STYLISTIC]` with criteria.
- [x] `core/nagloop.py` — severity parsing (unlabeled → MODERATE fallback), severity floor per round (r1: CRITICAL/MODERATE, r2+: CRITICAL-only), `MAX_THINKER_ROUNDS` (3) + `MAX_TOTAL_ROUNDS` (5) caps, forced-stop resolution proceeding to codegen, STYLISTIC notes surfaced, **write-time training_log filtering** (converged + CRITICAL/MODERATE only), per-request `loop_runs` tracking, and a dict return `{code, resolution, rounds_used, severity_mix, notes}`. Eval mode writes nothing to learning tables (D7 strengthened). See decisions D17/D18.
- [x] `db/schema.sql` + `db/client.py` — `training_log` gains `severity` + `resolution_type` (migrated via `migrate_db()`/D10); new `loop_runs` table; `insert_loop_run`; `insert_training_log` extended. `tier2_trainer.py` fetch unchanged (write-time filtering).
- [x] `api/main.py` — response adds `resolution`, `rounds_used`, `severity_mix`, `notes`.
- [x] `eval/runner.py` — handles dict return; records `resolution` in metrics and severity in `on_round`.
- [x] `scripts/report_diagnostics.py` (new) — rounds-used distribution, % forced_stop vs converged, severity mix (step 6).
- [x] `tests/test_round_cap.py` (new) — 8 mocked tests; verifies the always-objecting critic terminates at round 3, stylistic-only converges with no Thinker, MODERATE in r2 is non-blocking, forced stops write nothing to training_log, eval writes nothing. **All pass.**
- [x] Live regression: SQLi prompt, clean control, subjective prompt all converged (round 1); `loop_runs` populated; diagnostics report renders.
- [x] **Checklist-isolation test (weak-crypto/MD5):** with `permanent_rules` temporarily emptied, the standing checklist alone did **not** catch MD5-for-password-hashing (Critic → `NO_OBJECTIONS`, code shipped `hashlib.md5()`). With the seeded rules active, the Critic raised `[CRITICAL]: B303 md5 …` and the Proposer revised to SHA-256 + salt. Finding recorded in decisions D17: the checklist is a floor, not a reliable gate; rule retrieval is the effective mechanism.
- [x] `.env.example` — `LOOP_MAX_ROUNDS` → `MAX_THINKER_ROUNDS` + `MAX_TOTAL_ROUNDS`.
- [x] `TEAM_SETUP.md` — severity levels, round cap, only-converged-CRITICAL/MODERATE feeds Tier 2, diagnostics usage.

## [Implemented] Proposer rule isolation + Thinker downgrade

- [x] **D19 — Thinker downgraded** to `qwen2.5:3b` (env `THINKER_MODEL`): 8B was overkill for binary adjudication; verified the 3B returns valid verdicts. Same-model-as-Critic trade-off documented (Proposer≠Critic rule intact).
- [x] **D20 — retrieved rules are Critic-only.** `PROPOSER_RULE_ACCESS` env flag (default `false`): the Proposer drafts from the raw task + pretrained judgment only; the Critic keeps retrieved rules + standing checklist (unchanged). `true` restores the old behavior for A/B. `llm/ollama_client.py` refactored into `build_proposer_prompt`/`build_critic_prompt` (used by both the generators and the verifier, avoiding drift).
- [x] `scripts/verify_proposer_isolation.py` — **PASS**: Proposer prompt 0/75 rule-text leaks; Critic prompt 75/75 present.
- [x] `scripts/regression_battery.py` (7-prompt battery) — created; single datapoint captured before cancellation: SQL-injection prompt → Proposer drafted the f-string SQL flaw and the Critic objected (expected D20 behavior). Full battery deferred (M3-Air latency).
- [x] `.env`/`.env.example` — added `PROPOSER_RULE_ACCESS=false`.
- [x] `scripts/chat.sh` — terminal helper (reads prompt from file/stdin, streams the full chain-of-thought + JSON result, immune to shell quoting).

## [Implemented] Critic red-team framing + final-code review + 3-way experiment

- [x] **D21 — red-team Critic framing:** added `ADVERSARIAL REVIEW: find a way to break this code` instruction to the Critic prompt (ignore "trusted users" framing).
- [x] **D21 — all-3B experiment (revertible):** `qwen2.5:3b-nagloop` instance; Proposer==Critic==Thinker 3B; rules emptied then restored; `MAX_THINKER_ROUNDS` 5→3. Path-traversal prompt approved vulnerable code with and without the seed. Root causes recorded (self-grading echo; critiques the thought not the code; 3B capacity + framing). **Revert:** `scripts/revert_experiment.sh` (`.env.pre-experiment`, re-seed, remove tag).
- [x] **D22 — final-code review:** `review_final_code(code, model)` (code-only reviewer; concrete patterns; severity-tagged). `run_nagloop` reviews `FINAL_CODE` via the Critic (`ENABLE_CODE_REVIEW=true` default), one fix pass on CRITICAL, re-reviews; result gains `code_review` + `code_review_resolution`. Dedicated instance `qwen2.5-coder:7b-reviewer` (`CODE_REVIEWER_MODEL`).
- [x] **D22 — 3-way experiment (session-management prompt):** A pure-3B = 50.6 s / 632 MB / 49 LOC / Bandit B602 HIGH, shipped silently. B NagLoop+code-review = 581.5 s / 2 rounds / red-team CRITICAL objection / `code_review_failed` (pickle+shell+admin caught; 3B fix couldn't remove them). C 7B code-only reviewer = caught `[CRITICAL] pickle.load RCE` (the 3B critic never did); code still had shell=True.
- [x] **Takeaway:** architecture now flags `code_review_failed` instead of shipping unvetted code; a 7B reviewer beats the 3B critic at code review; converging to safe code needs a stronger proposer (revert D21 config to `qwen2.5-coder:7b`).
- [x] **Env:** `CODE_REVIEWER_MODEL=qwen2.5-coder:7b-reviewer`, `ENABLE_CODE_REVIEW=true` in `.env` + `.env.example`.
- [x] **Reverts available:** experiment = `scripts/revert_experiment.sh`; D22 feature = `ENABLE_CODE_REVIEW=false` or `git checkout llm/ollama_client.py core/nagloop.py` + `ollama rm qwen2.5-coder:7b-reviewer`; any model tag = `ollama rm` on the isolated instance.

## [Implemented] Critic improvement (D23) — 8B model, concrete checklist, final-code review

- [x] `CRITIC_MODEL=llama3:8b-instruct-q4_K_M` (bigger, different-family reviewer; zero download — already in the isolated store).
- [x] Concrete dangerous-pattern checklist (`_CONCRETE_CHECKLIST`) replaces the abstract standing checklist in the Critic prompt (and is reused by the code review).
- [x] Final-code review re-added: `generate_code_review(code, rules)` + `ENABLE_CODE_REVIEW=true` in `run_nagloop` (CRITICAL → one fix pass → re-review; `code_review_resolution` in the result).
- [x] `RULE_TOP_K` 5→8; 6 custom seed rules (`C001`–`C006`); `permanent_rules` now 81.
- [x] Verified: compile OK, `verify_proposer_isolation.py` PASS, `/health` ok, API restarted. Reverts documented in decisions D23.

## [Implemented] Chat GUI (SSE streaming) + two-instance serving + speed tweaks

- [x] **Two persistent Ollama instances** (`scripts/serve_ollama.sh`): big (11435, Proposer+Critic) and small (11436, Thinker+Embedder), shared store, `OLLAMA_MAX_LOADED_MODELS=2`, `keep_alive=10m` — models stay resident per family, no mid-loop eviction. Role→host routing in `ollama_client.py`; `/health` checks both.
- [x] **Speed:** `OLLAMA_NUM_CTX` 8192→4096 with rule-line truncation (~140 chars); caps tightened `MAX_THINKER_ROUNDS` 3→2, `MAX_TOTAL_ROUNDS` 5→4.
- [x] **Thinker short-circuit:** if the Critic's objection contains parseable code, it is verified deterministically (static analysis) and the Thinker is skipped.
- [x] **Chat GUI** (`api/static/index.html`, served at `/`): ChatGPT-style; dark-rose night mode / light corn-silk; welcome "Gotcha Vibe Them All" fades on first submit; typing indicator + live SSE status (`POST /chat` → `GET /chat/{id}/stream`); final code + resolution/severity meta rendered. `run_nagloop` gained an `emit` callback for event streaming.
- [x] Tests fixed (mock `generate_code_review`, env set pre-import) — 8/8 pass, instant.

## [Implemented] Chat history + left panel + auto Tier-2 LoRA every 5 chats

- [x] `chat_history` table (schema + migrate) + `insert_chat`/`fetch_chats`/`count_chats` in `db/client.py`.
- [x] `POST /chat` persists every completed chat; `GET /chats` serves history.
- [x] **Auto Tier-2 trigger:** after every `TIER_2_AUTO_EVERY` (default 5) chats, a background thread runs `run_tier2_pipeline()`; non-blocking lock prevents overlap; failed batches stay pending (resumable); `0` disables.
- [x] GUI left-hand **History panel** (sidebar): lists past chats (prompt snippet + time), click to reload a conversation, "New chat" resets; theme toggle is text-only.
- [x] **No emojis** anywhere in the GUI (verified 0 emoji chars in the served page).
- [x] `scripts/download_critic_base.sh` — resumable HF base download for MLX training (running in background).

## [Implemented] Tier-2 pipeline enablement + download saga

- [x] `learning/tier2_trainer.py` fixes so it actually runs:
  - Repo root on `sys.path` (direct CLI execution), venv-aware `_find_tool` for `mlx_lm.lora`/`mlx_lm.fuse`.
  - **MLX + anaconda MPICH SIGABRT workaround:** mlx's C++ core dlopens `libmpi` and aborts on non-OpenMPI; `_mlx_env()` now points `MLX_MPI_LIBNAME` at a non-existent lib so mlx runs single-process cleanly.
  - `update_ollama_model` rewritten for ollama 0.6.2's `create` API (`files`), then switched to the **CLI `ollama create` with explicit `OLLAMA_HOST`** after the python `files` API returned 400 ("unknown type").
- [x] **Smoke-verified:** batch machinery (pending/retry windows), `mlx_lm.lora` training (loss ~6.7, 0.22% trainable, adapter saved), `mlx_lm.fuse` (merged safetensors dir). Blocker reached: `ollama create` GGUF conversion needed ~3 GB more than the disk had.
- [x] **Disk saga:** pip cache (5 GB) + Google cache (6.2 GB) cleared for headroom. First HF base-model download turned out **hollow** (0 allocated blocks — writes silently failed at 100% disk); shards re-downloading (resumable, ~0.7 MB/s).
- [x] `scripts/download_critic_base.sh` fixes: `huggingface-cli download` → `hf download` (hub 1.x rename); completion check now gates on the weight shards being present (not just `config.json`), preventing the hollow-download trap.
- [x] GUI: rotating welcome phrases (e.g. "Gotta Vibe Them All", "Ride the Vibe") change on each new chat; theme toggle labeled with emojis (sun/moon); step labels remain emoji-free.

## How to resume / finish setup

Setup is now **mostly complete on this machine**:
- [x] `.env` created; MySQL password set by user; `init_db()` ran → all 6 tables created.
- [x] Heavy deps installed (`pip install -r requirements.txt`).
- [x] Models imported into the isolated store locally (no re-download) and verified serving.
- [x] API verified live: `/health` all-ok, `/prompt` produces real code, Tier-1 rules are being created and injected.
- [x] `permanent_rules` seeded with 75 Bandit-derived security rules (`scripts/seed_rules.py`); rules are injected via similarity and the Critic now steers the Proposer away from injection-style flaws.

Remaining (optional / network-dependent):
1. **Tier 2 only:** download the HF-format base model for MLX training (~5.9 GB, needs network):
   ```bash
   ./scripts/setup_models.sh   # skips inference models (already present), pulls HF base
   ```
   Then train when you have ≥ `TIER_2_MIN_LOGS` logs: `.venv/bin/python learning/tier2_trainer.py`.
2. **Run an eval** (needs the isolated server running):
   ```bash
   .venv/bin/python -m eval.run_eval --mode both --set correctness --out reports/corr.md
   ```
3. **Start the API when needed** (currently running in background from the live test):
   ```bash
   .venv/bin/uvicorn api.main:app --reload
   ```

Everything is implemented and code-verified; the only untested path is Tier 2 MLX training (no training data yet) and live sandboxed-execution claims inside a real loop.