# NagLoop

NagLoop is a multi-agent AI coding system that enforces adversarial verification before generating code. It uses a "Proposer -> Critic -> Thinker" loop to ensure code plans are sound, secure, and adhere to injected rules before the code is actually written.

## Architecture

- **Proposer (`qwen2.5-coder:7b`)**: Drafts a logical plan/thought.
- **Critic (`qwen2.5:3b`)**: Nags and finds flaws in the thought based on injected rules.
- **Thinker (`llama3:8b-instruct`)**: Adjudicates arguments between the Proposer and Critic.
- **Embedder (`nomic-embed-text`)**: Converts prompts and rules into vectors for semantic retrieval.

## Ollama isolation (Option A)

NagLoop runs on its **own Ollama server** with a **project-local model store** so it never contaminates the shared `~/.ollama` used by your other projects. Port `11435`, store in `.ollama/`.

- Start it: `./scripts/serve_ollama.sh` (idempotent — safe to run anytime)
- Models: `./scripts/import_models.sh` imports them **from your existing shared store locally** (hard-links blobs, ≈0 disk, shared store is only read, no re-download). `./scripts/setup_models.sh` does the import automatically and falls back to `ollama pull` only for models not present locally.
- `ollama pull`/`ollama create` (Tier 2) always target the isolated instance via `OLLAMA_HOST`.

## Setup

1. Install dependencies:
   ```bash
   python3 -m venv venv && source venv/bin/activate
   pip install -r requirements.txt
   ```
2. Set up the database:
   Copy `.env.example` to `.env` and fill in your MySQL credentials, then:
   ```bash
   python3 -c "from db.client import init_db; init_db()"
   ```
3. Prepare models (into the isolated store):
   ```bash
   ./scripts/setup_models.sh
   ```
   This imports the 4 inference models locally from `~/.ollama` (no download), falling back to `ollama pull` if any are missing locally. The HF-format base model for Tier 2 MLX training (~5.9 GB) is the only download, and only needed if you train.

## Run

```bash
uvicorn api.main:app --reload
```

Visit `http://127.0.0.1:8000/docs` to test the API endpoints. Submit a prompt to `POST /prompt` to watch the Proposer and Critic fight it out! `GET /health` reports the isolated Ollama + MySQL status.

## Evaluate

```bash
python3 -m eval.run_eval --mode both --set security --out reports/security.md
python3 -m eval.run_eval --critic-ab qwen2.5:3b nagloop-critic:v<ts>  # critic A/B
python3 -m eval.run_eval --label                                     # add ground truth
```

Eval runs never pollute the rule store (`EVAL_MODE` skips temp-rule writes) and eval rows (`source='eval'`) are excluded from Tier 2 training.

## Adversarial asymmetry (D20)

Retrieved rules are injected into the **Critic** only — the Proposer drafts from the raw prompt + its pretrained judgment (set `PROPOSER_RULE_ACCESS=true` in `.env` to A/B the old shared-rules behavior). Verify isolation: `python scripts/verify_proposer_isolation.py` (expect PASS).

The loop also reviews the **final code**, not just the plan (D22): after generation, the Critic reviews the artifact (`ENABLE_CODE_REVIEW`, default on); CRITICAL findings trigger one fix pass and the response reports `code_review_resolution`. `CODE_REVIEWER_MODEL` can point at a dedicated reviewer instance.

To run a prompt from the terminal with the full chain-of-thought streamed (thought / critic objection / proof / thinker / final code + JSON result), immune to shell quoting:

```bash
printf 'your prompt here' | ./scripts/chat.sh
```

## Status

Verified live on the reference Mac (Aug 2026): isolated Ollama serves all 4 models; `GET /health` → all-ok; `POST /prompt` runs the full Proposer→Critic→Thinker loop and returns real code; Tier-1 learning injects temp rules across prompts; the eval harness produces reports and writes `eval_runs`/`eval_log`. See `changelog.md` for the full remediation history and `decisions.md` for design decisions.