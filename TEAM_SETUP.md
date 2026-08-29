# NagLoop — Team Setup Guide

Welcome to the backend backbone of NagLoop! The core adversarial loop (Proposer -> Critic -> Thinker -> Verification) and the FastAPI serving layer are fully implemented.

Since the LLMs take up several gigabytes (around ~4.7 GB total, plus a ~5.9 GB HF copy for Tier 2 training) and require some local DB configuration, follow this guide to get your local environment running.

## 1. Prerequisites
You need the following installed on your Mac:
- **Python 3.9+**
- **Ollama** (The Mac app or CLI) — used to serve the *isolated* NagLoop instance
- **MySQL** (via Homebrew: `brew install mysql`)

## 2. Ollama isolation (important)

NagLoop never touches the shared `~/.ollama` used by your other projects. It runs its **own** Ollama server with a project-local store:

- Port: `11435` (your shared Ollama keeps `11434`)
- Store: `<repo>/.ollama` (gitignored)

Start the isolated server and prepare the models:
```bash
./scripts/serve_ollama.sh
./scripts/setup_models.sh
```
`serve_ollama.sh` is idempotent — safe to run any time. If the isolated server is already up, it does nothing.

## 3. Environment Setup
Clone the repository and set up your virtual environment:
```bash
git clone <your-repo-url>
cd NagLoop
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## 4. Configuration & Database
1. Copy the environment variables template:
   ```bash
   cp .env.example .env
   ```
2. Update the `.env` file with your local MySQL `root` password. `OLLAMA_HOST` already points at the isolated instance (`http://127.0.0.1:11435`).
3. Initialize (and migrate) the database:
   ```bash
   python3 -c "from db.client import init_db; init_db()"
   ```
   This creates `permanent_rules`, `temp_rules`, `training_log`, `training_batches`, `eval_runs`, `eval_log`, `loop_runs`, and adds any columns missing from an existing database.

> **Adversarial asymmetry (D20):** retrieved rules (`permanent_rules` + `temp_rules`) are injected into the **Critic** only. `PROPOSER_RULE_ACCESS=false` (default) keeps the Proposer drafting from the raw prompt + its own judgment; set it `true` in `.env` to restore rules-in-Proposer behavior for A/B. Verify isolation anytime with `.venv/bin/python scripts/verify_proposer_isolation.py` (expect PASS).
>
> **Final-code review (D22):** the loop now reviews the shipped code, not just the plan. After `FINAL_CODE` is generated, the Critic reviews it (`ENABLE_CODE_REVIEW=true` default; `CODE_REVIEWER_MODEL` selects a dedicated reviewer instance); CRITICAL findings trigger one fix pass, and the response includes `code_review_resolution` (`code_review_passed` / `_passed_after_fix` / `_failed`). Set `ENABLE_CODE_REVIEW=false` to disable.
>
> **Revert experiment config:** `scripts/revert_experiment.sh` restores `.env` (from `.env.pre-experiment`), re-seeds the 75 rules, and removes the experiment model tag (`qwen2.5:3b-nagloop`). Backups kept: `.env.pre-experiment`, `permanent_rules_backup.json`. D22 code can be disabled via `ENABLE_CODE_REVIEW=false` or reverted with `git checkout llm/ollama_client.py core/nagloop.py` + `ollama rm qwen2.5-coder:7b-reviewer`.

## 5. Prepare the Models (no re-download if you already have them)

```bash
./scripts/setup_models.sh
```

This prefers a **local import** — no network, no re-downloading:

1. `scripts/import_models.sh` imports the 4 inference models from your machine's existing shared store (`~/.ollama/models`) into the isolated `.ollama` store by **hard-linking blobs** (≈0 additional disk) and copying manifests. The shared store is only ever **read**; it is never modified, so other projects are unaffected. If any model is missing locally, `setup_models.sh` falls back to `ollama pull` for just that model.
2. It then downloads the HF-format `Qwen/Qwen2.5-3B-Instruct` (~5.9 GB) into `models/` — **only needed for Tier 2 MLX training**, so it can be skipped if you won't train.

*(The first-ever pull is ~4.7 GB of Ollama weights; if you've never used these models locally, a download is required.)*

## 6. Run the Server
```bash
uvicorn api.main:app --reload
```
Visit `http://127.0.0.1:8000/docs` to test the API endpoints. Submit a prompt to `POST /prompt` to watch the Proposer and Critic fight it out!

- `GET /health` — isolated Ollama + MySQL status.
- `POST /maintenance` with `{"enabled": true}` — puts the server in maintenance mode (Tier 2 training guard). While enabled, `/prompt` returns 503.
- `GET /maintenance` — current serving activity + maintenance state.

## 7. Tier 2 Learning Loop

The core loop automatically writes arguments to the `training_log` table. Once you have accumulated at least `TIER_2_MIN_LOGS` (default 5), run the MLX trainer to bake the Critic's corrections into the weights:

```bash
python3 learning/tier2_trainer.py
```

### Severity tagging & round cap (what actually reaches Tier 2)

The Critic always reviews against the retrieved rules **plus** a standing security/robustness checklist, and tags every objection:

- **[CRITICAL]** — security vulnerability, data loss/corruption, or a correctness bug that breaks the requirement
- **[MODERATE]** — real but non-critical (missing error handling, performance, fragile assumption)
- **[STYLISTIC]** — naming/formatting/readability

The loop behavior:

- **Round 1:** CRITICAL *or* MODERATE objections trigger a Thinker adjudication.
- **Rounds 2+:** only CRITICAL objections keep the loop going (escalating threshold).
- **`MAX_THINKER_ROUNDS`** (default 3) caps Thinker adjudications; at the cap the loop **forces resolution** and proceeds to code generation.
- STYLISTIC-only objections are surfaced as non-blocking notes with the final code and never trigger a Thinker round.

**Only `converged` requests with CRITICAL/MODERATE objections are written to `training_log`** (write-time filtering), so Tier 2 never trains on unresolved disagreement. Forced-stop requests are recorded in `loop_runs` (per-request diagnostics, not training data).

**What this script does (and how it stays traceable):**
1. Pulls the next window of `source='live'` logs past the last completed batch (bookmark in `training_batches`).
2. Records a `batch_id` as `pending` before training — a failed run retries the same window; nothing re-trains or is skipped.
3. Fine-tunes an MLX LoRA adapter on `Qwen2.5-3B-Instruct` using Apple Metal.
4. Fuses the adapter, registers a versioned tag (`nagloop-critic:v<timestamp>`) into the **isolated** Ollama store.
5. Folds **only** the `temp_rules` that came from that batch's objections (marked `folded_into_weights` + `adapter_version` + `folded_batch_id`).

**OOM guard:** Tier 2 is Metal-heavy. Do not run it while the server is serving requests — either stop uvicorn, or set `POST /maintenance {"enabled": true}` first.

### Loop diagnostics (tuning the round cap)

```bash
python3 scripts/report_diagnostics.py --days 7
```

Reports rounds-used distribution, % forced_stop vs converged, and the severity mix — signals for tuning `MAX_THINKER_ROUNDS` / `MAX_TOTAL_ROUNDS` and the Critic's aggressiveness.

## 8. Evaluation

```bash
python3 -m eval.run_eval --mode both --set all --out reports/all.md
python3 -m eval.run_eval --critic-ab qwen2.5:3b nagloop-critic:v<ts>
python3 -m eval.run_eval --label
```
Eval runs never pollute the rule store (`EVAL_MODE` skips temp-rule writes) and eval rows (`source='eval'`) are excluded from Tier 2 training. See `eval/datasets/` for the starter sets.