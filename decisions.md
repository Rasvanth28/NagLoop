# NagLoop — Design Decisions Log

Record of every design decision made during the remediation build. Updated as decisions are made. Each entry records the decision, the rationale, and (where relevant) the rejected alternative.

## D1. Ollama isolation mechanism (Option A) — Phase 0
- **Decision:** Run a second, dedicated Ollama server for NagLoop with `OLLAMA_MODELS=<repo>/.ollama` and `OLLAMA_HOST=127.0.0.1:11435`. All NagLoop tooling (pull, create, serve, python client) targets this instance via `OLLAMA_HOST`. The shared `~/.ollama` used by other projects is never read or written by NagLoop.
- **Rationale:** Tier 2's `ollama create` self-modifies the model store; a separate store makes contamination structurally impossible, not just convention-based. The shared instance keeps port 11434.
- **Rejected:** tag-namespacing on the shared instance (still writes tags/disk into shared store); containerized Ollama (overhead, arch doc §8 rejects Docker for v1).
- **Why 11435:** default 11434 stays with the user's other projects; anything else on 11435 conflicts at runtime but is configurable via env.
- **Start script is idempotent:** checks `GET /api/tags` on the port before launching, so re-runs never spawn duplicate servers.

## D2. Dependency version pins — Phase 1
- **Decision:** Pin exact versions of all load-bearing packages (verified against PyPI as of Aug 2026, targeting Python 3.13 on Apple Silicon): `ollama==0.6.2`, `mlx-lm==0.31.3`, `mlx==0.32.2`, `bandit==1.9.4`, `semgrep==1.175.0`, `fastapi==0.136.1`, `uvicorn==0.47.0`, `mysql-connector-python==26.7.0`, `numpy==2.5.2`, `python-dotenv==1.1.0`, `hypothesis==6.165.10`, `huggingface-hub==1.29.0`, `transformers==5.16.1`, `datasets==5.0.1`, `tqdm==4.70.0`. Minor transitive deps (sentencepiece, protobuf, pyyaml, jinja2) use constrained ranges.
- **Rationale:** mlx-lm 0.31.3 requires `mlx>=0.31.2` and `transformers>=5`; numpy must be ≥2.x for Python 3.13. Freezing prevents silent breakage (e.g. deprecated `embeddings()` API, mlx CLI drift) between now and demo day.
- **Note:** `datasets`+`tqdm` are required by the `mlx_lm.lora` training CLI and must be installed (mlx-lm lists them under its `train` extra; the bare package does not install them by default).

## D3. Model tags and inference config move to env — Phase 1
- **Decision:** All four model tags plus `keep_alive` and `num_ctx` are read from `.env` (with current values as defaults) in `llm/ollama_client.py`, instead of hardcoded constants.
- **Rationale:** Matches arch doc §10 ("config lives in .env"); enables A/B of critic `v0` vs `vN` (Phase 5) and per-project model choices without code edits.
- **`keep_alive`:** default `30s` — short enough that models don't stay resident and evict other projects' models, long enough to avoid reload thrash across the multiple calls within one loop (proposer→critic→thinker). `0` (strict unload) is available via env.
- **`num_ctx`:** default `8192` — thoughts + top-5 rules + prompt routinely exceed Ollama's default context; silent truncation was a real risk.

## D4. Claim verification routing — Phase 2
- **Decision:** A proof is "checkable" **only if** it contains parseable Python code (extracted via fenced blocks or import/def-leading blocks, validated with `ast.parse`). The `[CHECKABLE]/[SUBJECTIVE]` marker is parsed for logging only; routing is code-driven. Proofs without parseable code always route to the Thinker and are recorded as `[LOW_CONFIDENCE]`.
- **Rationale:** the old path fed prose to Bandit producing meaningless verdicts (the core correctness bug).
- **Static vs execution:** top-level executable statements (calls/main-guard, non-import/def) → `execution`; otherwise → `static`. Static (bandit/semgrep) is the safe default.
- **Rejected:** `raise ValueError` on unrecognized output — would crash the loop on off-script model output; soft fallback to Thinker is safer.

## D5. Sandbox hardening — Phase 3
- **Decision (final):** the sandboxed code runs on the **base interpreter in isolated mode** (`sys._base_executable -I`), which never needs to read anything under `/Users` (no `pyvenv.cfg`, no venv/user site-packages). The seatbelt profile therefore uses: `(deny default)`, `deny file-read* (subpath "/Users")`, `allow file-read*` (everything else), writes scoped to the temp dir, `(deny network*)`. CPU/mem caps via `resource.setrlimit()` in a `preexec_fn` inside the child before exec.
- **Verified empirically (Aug 2026, anaconda Python 3.13 on macOS):** trivial + stdlib + numpy run; network denied; `~/.ssh` reads denied; outside-temp writes denied; infinite loop killed by timeout.
- **Rationale:** arch doc §8 promises caps the code never enforced; a verification proof that loops/allocates must not be able to take down the host or exfiltrate secrets.
- **Why not a subpath allowlist:** empirically, a strict `file-read* (subpath ...)` allowlist made the anaconda py3.13 interpreter SIGABRT (it reads system paths that vary by install), and seatbelt `deny` rules take precedence over `allow` carve-outs (the venv carve-out could not override a `deny /Users`). The deny-home + allow-else approach is robust and still blocks the highest-value data (~/.ssh, ~/.aws, ~/.env, project files).
- **Cost:** venv-only packages are NOT importable in the sandbox (base site-packages, incl. numpy 1.26.4, still are). Sandboxed proofs/hidden tests should stick to stdlib.
- **macOS caveat:** `setrlimit(RLIMIT_AS, ...)` returns `EINVAL` on macOS (address-space limits unsupported) — `RLIMIT_AS`/`RLIMIT_DATA` are applied best-effort; the enforced `RLIMIT_CPU`, seatbelt, and wall-clock timeout are the real protection.

## D6. Tier 2 batch traceability — Phase 4
- **Decision:** Forward-window bookmarking via a `training_batches` table (`log_min_id`/`log_max_id`, `status` pending/done). Rows are fetched `WHERE source='live' AND id > last_log_max_id ORDER BY id ASC LIMIT N`. A batch is recorded `pending` before training and flipped to `done` only after `ollama create` succeeds, so a failed run retries the same window — nothing re-trains or gets skipped.
- **Fold correlation:** `mark_rules_as_folded` joins `temp_rules.rule_text = CONCAT('Avoid this failure: ', training_log.objection)` for rows in the batch. Chosen over a `source_log_id` foreign key to avoid extra schema, and because the rule-text template is stable.
- **Tag naming:** `nagloop-critic:v<ts>` (not `qwen2.5:critic-v<ts>`) to avoid namespace confusion with the base model tag.

## D7. Eval contamination controls — Phase 5
- **Decision:** `EVAL_MODE` env flag: `core/nagloop.py` skips `insert_temp_rule` entirely and tags `training_log` rows `source='eval'`. Tier 2's fetch excludes `source='eval'`, and `eval_log` holds results. This keeps eval data out of both the rule store and the training set.
- **CLI:** argparse (stdlib), no new dependency; keeps the demo footprint small.

## D8. Tier 2 vs serving OOM guard — Phase 6
- **Decision:** In-process `active_requests` counter + `in_maintenance` flag in `api/main.py`; `/prompt` returns 503 while in maintenance, and `POST /maintenance` toggles it. Tier 2's CLI remains a separate process, so the enforced guard is: don't run the Tier 2 CLI while the server is serving (documented in TEAM_SETUP). The counter/flag protects any future in-process trigger.
- **Rejected:** a `threading.Lock` around every handler — serializes all requests and doesn't prevent a request landing mid-training.

## D9. `/health` targets the isolated instance — Phase 6
- **Decision:** `/health` probes `GET /api/tags` on the **isolated** host (`127.0.0.1:11435`, from `OLLAMA_HOST`) plus MySQL `SELECT 1`.
- **Rationale:** with Option A, checking the shared instance's health would report healthy while NagLoop's own server is down.

## D10. DB migration strategy — Phase 4
- **Decision:** `init_db()` remains idempotent for fresh installs, and a new `migrate_db()` uses `information_schema.COLUMNS` to `ALTER TABLE`-add missing columns on pre-existing databases. MySQL does not support `ADD COLUMN IF NOT EXISTS`, so a metadata check + ALTER is used instead.
- **Rationale:** the DB may already exist (created by earlier phases/team); a fresh-schema-only approach would break the existing install and violate the "resumable" requirement.
- **Note:** the `UNIQUE KEY (rule_text)` on `permanent_rules` (needed for versioned upserts, D6) is only created on fresh installs via `schema.sql`. It is **not** added during migration, because a pre-existing table may contain duplicate rule_text rows that would make the index creation fail. If a migrated DB needs the unique key, dedupe `permanent_rules` first, then add it manually.

## D11. Fused-model tokenizer files — Phase 4
- **Decision:** before `ollama create` of a fused model, copy `config.json`, `tokenizer.json`, `tokenizer_config.json`, `tokenizer.model` from the HF base model into the fused dir if missing.
- **Rationale:** mlx-lm's `save_model` writes weights + config metadata but not necessarily all tokenizer files; `ollama create FROM <dir>` requires them. The copy is defensive and idempotent.

## D12. Eval baseline mode — Phase 5
- **Decision:** the baseline is the proposer model generating code directly (`generate_code_direct`) — no loop, no rules injection, no critic.
- **Rationale:** the whole premise of NagLoop is that adversarial verification beats single-model generation; baseline must be "the model alone," with identical pinned tags/temperature/seed for a fair paired comparison.

## D13. Rule-adherence verdicts are heuristic — Phase 5
- **Decision:** `rules`-set verdicts check generated code against a keyword map per expected rule (`RULE_KEYWORDS`) and record whether the critic objected. This is an explicit heuristic, not a guarantee.
- **Rationale:** a fully automated semantic rule check is out of scope for the hackathon; the keyword map is transparent, deterministic, and cheap. It still captures the two signals that matter: did the code violate the rule, and did the critic flag it.

## D14. `keep_alive` default `30s` (not `0`) — Phase 1
- **Decision:** `OLLAMA_KEEP_ALIVE=30s` by default.
- **Rationale:** `0` unloads immediately and would pay a full reload on the very next call within a loop (proposer→critic→thinker). 30s keeps models loaded just long enough for one loop while still releasing them so other projects' models aren't evicted. Strict unload remains available via env.

## D16. Seeding `permanent_rules` from Bandit + best-effort Semgrep — runtime
- **Decision:** `scripts/seed_rules.py` seeds 75 permanent rules from Bandit's built-in checks (42 plugin checks via module-docstring metadata + 59 blacklist entries with `message`/`cwe`/`level`), rewritten into the `"Avoid this failure: <B-id> <name>: <description>"` convention. Best-effort Semgrep `p/bandit` layer adds CWE/OWASP citation metadata for flaws Bandit's CWE set doesn't already cover.
- **Why Bandit first:** it's local (no download), and it's exactly what `run_static_analysis` enforces — so Critic objections and Bandit verdicts stay consistent.
- **Semgrep layer:** `semgrep.dev/p/bandit` serves an SPA (no JSON) and `registry.semgrep.dev` did not resolve on this machine → the layer skips gracefully with a warning. It activates automatically when the registry is reachable. Dedup policy: Semgrep only adds rules whose CWE Bandit doesn't already cover; never collapses distinct Bandit checks that share a CWE (e.g. B301/B302 both CWE-502 stay distinct).
- **Idempotent:** `promote_rule_to_permanent` upserts on the `rule_text` unique key and bumps `version` on re-seed; `--dry-run` supported.
- **Verified live (Aug 2026):** after seeding, the `get_user` MySQL prompt retrieved injection-adjacent rules (B611/B601/B609 top-5) and the Proposer switched to a parameterized SQLAlchemy query — no SQL injection. The Critic approved the secure plan. Known characteristic: embedding-based top-5 retrieval sometimes places the single most-on-point rule (B608) just outside the window (`sim` 0.50–0.58); if this matters, raise `RULE_TOP_K`.

## D15. Local model import (no re-download, no contamination) — runtime
- **Decision:** `scripts/import_models.sh` populates the isolated store from the machine's shared `~/.ollama/models` by **hard-linking blobs** (content-addressed, immutable → zero disk cost) and **copying manifests**. The shared store is only ever READ. `setup_models.sh` now imports locally first and falls back to `ollama pull` only for models not present locally.
- **Why hardlinks are safe:** blobs are `sha256`-named and never modified in place; if either store prunes a blob, the other keeps its own link (inode survives). Verified: all 3 non-coder blobs share inodes; `df` showed ~0 new disk consumed.
- **Corruption incident (Aug 2026):** an earlier `ollama pull` that "failed at the manifest step" had left a **corrupt** blob in the isolated store — identical byte size (4,683,074,048) but wrong sha256 (`c5048c…` vs `60e05f…`). It produced garbage `@@@` output. **Lesson:** size is not integrity — `import_models.sh` now verifies `shasum -a 256` before finalizing any `-partial` blob, and otherwise replaces it with a hardlink to the shared (verified) blob. The corrupt blob was removed and the model re-tested green.
- **Deferred:** the HF-format `Qwen2.5-3B-Instruct` base (≈5.9 GB) has no local copy (shared store is GGUF) and is only needed for Tier 2 MLX training; it still requires a download when the network recovers.

## D17. Severity tagging, capped Thinker rounds, and restricted training_log — feature
- **Broadened Critic checklist:** the Critic's system prompt now carries a standing, always-active security/robustness checklist (injection, hardcoded secrets, insecure deserialization, weak crypto, missing input validation, unbounded resource use, auth/authorization gaps, path traversal) **in addition to** retrieved `permanent_rules`/`temp_rules`, which take priority/specificity. Rationale: with zero or weak rule retrieval, the Critic previously approved even vulnerable plans (the `get_user` SQLi case) — the checklist is the floor beneath retrieval.
- **Severity tagging:** every objection must carry `[CRITICAL] | [MODERATE] | [STYLISTIC]`, with clear criteria in the prompt. Unlabeled output defaults to MODERATE (real-but-non-critical) so a format slip can't silently weaken the loop. Rationale: lets the loop spend its scarce Thinker rounds on signal, and gives diagnostics a severity mix.
- **Capped Thinker rounds with an escalating threshold:** `MAX_THINKER_ROUNDS` (default 3, env-driven per D3). Round 1 accepts CRITICAL or MODERATE to trigger a Thinker round; rounds 2+ accept only CRITICAL. At the cap the loop **forces resolution** (proceeds to code generation) instead of looping. The floor is tied to **Thinker rounds** (faithful to the spec): checkable static-analysis claims don't consume Thinker rounds, so a `MAX_TOTAL_ROUNDS` (default 5) safety net guarantees termination for degenerate checkable-failure loops. **Rejected:** unbounded rounds (noise/latency cost, can loop forever) and a flat severity threshold across all rounds (doesn't bias the loop toward terminating on real signal).
- **training_log is write-time filtered:** only `resolution_type == 'converged'` requests with CRITICAL/MODERATE objections write rows (severity + resolution_type columns). Forced-stop requests are recorded in `loop_runs` (per-request: prompt, resolution_type, rounds_used, severity_mix) but never in `training_log`, so `tier2_trainer.py`'s fetch (source='live', id > bookmark) needs **no change** and never trains on unresolved disagreement. Write-time filtering was chosen over read-time because it keeps Tier 2's query untouched and the exclusion is auditable at the source.
- **EVAL_MODE (D7) strengthened:** in eval mode `run_nagloop` now writes **nothing** to `training_log`, `temp_rules`, or `loop_runs`; all eval results flow through `eval_log` via the runner (critic metrics already read from `eval_log`, so no loss).
- **Verified:** 8 unit tests (tests/test_round_cap.py) with mocked models confirm the always-objecting critic terminates at round 3 (forced_stop), stylistic-only objections converge without a Thinker round, MODERATE in round 2 is non-blocking, forced stops write nothing to training_log, and eval mode writes nothing. Live: SQLi prompt, clean control, and a subjective prompt all converged cleanly.
- **Empirical finding (checklist-alone is a weak floor):** with `permanent_rules` temporarily emptied and `hash_password` using MD5, the standing checklist alone did **not** catch it — the Critic returned `NO_OBJECTIONS` and the code shipped `hashlib.md5()`. Re-running the same prompt with the 75 seeded rules active, the Critic raised `[CRITICAL]: B303 md5: Use of insecure MD2, MD4, MD5, or SHA1 hash function.` (citing the retrieved rule by ID), and the Proposer revised to SHA-256 + salt. **Conclusion:** the standing checklist is a floor, not a reliable gate — on the 3B critic it misses concrete instances (MD5-for-passwords) that the retrieved rules catch. Rule retrieval (the seeded Bandit-derived rules) is the effective mechanism; keep `RULE_TOP_K` ≥ 5 and keep seeding. If checklist-only coverage is required later, strengthen the critic prompt or use a larger critic model.

## D18. `run_nagloop` returns a result dict — feature
- **Decision:** `run_nagloop` now returns `{code, resolution, rounds_used, severity_mix, notes}` instead of a bare code string. The API response adds `resolution`, `rounds_used`, `severity_mix`, and `notes` (additive; `status`/`code` unchanged). Rationale: the loop's outcome (converged vs forced_stop) and non-blocking STYLISTIC notes must be surfaced to the caller for step 4/2a. The old `"ERROR: Failed to resolve..."` escalation path is gone — the loop always proceeds to code generation after a forced stop.

## D19. Thinker downgraded to `qwen2.5:3b` — feature
- **Decision:** `THINKER_MODEL` changed from `llama3:8b-instruct-q4_K_M` to `qwen2.5:3b` (env-driven, per D3). The Thinker's job is a binary `PROPOSER_WINS`/`CRITIC_WINS` adjudication + brief justification — the 8B (biggest, slowest model, 4.9 GB, slow load, high RAM) was overkill. `qwen2.5:3b` (already in the isolated store, hardlinked) handles it correctly and much faster.
- **Trade-off:** the Thinker now shares its model with the Critic. The arch doc's hard rule is **Proposer ≠ Critic** (no self-grading); Thinker==Critic-model weakens adjudicator diversity but does not violate that rule. A different-family small model would require a download (network flaky on this machine), so `qwen2.5:3b` is the pragmatic pick.
- **Verified:** direct `adjudicate_with_thinker` call with the 3B returned `VERDICT: CRITIC_WINS` + a valid justification.

## D20. Rule isolation: retrieved rules are Critic-only — feature
- **Decision:** retrieved rules (`permanent_rules` + `temp_rules`) are injected into the **Critic's** prompt only. The Proposer drafts from the raw task prompt + its pretrained judgment alone, gated by `PROPOSER_RULE_ACCESS` (default `false`, env-driven per D3). Setting it `true` restores the pre-D20 behavior (rules also injected into the Proposer) for A/B testing. Critic embedding/retrieval/injection is **unchanged** — this change is scoped strictly to the Proposer's path.
- **Rationale:** preserves the adversarial asymmetry the architecture depends on — the Proposer represents *"what a model produces given a normal prompt,"* the Critic represents *"a specialized reviewer with rule context."* Rule-sharing collapsed this: the Proposer pre-emptively avoided flaws it had been handed, so the Critic rarely had real objections to make, starving Tier 1/Tier 2 of genuine objection signal (the earlier `get_user`/MD5 runs approved with 0 objections were the symptom).
- **Step-2 finding (confirmed, not assumed):** `temp_rules` were **also** leaking to the Proposer through the same combined `rules` list (`get_relevant_rules` returns permanent + unfolded temp rules in one list passed to both roles) — no separate "in-session learning → Proposer" path existed. Both are now excluded from the Proposer path when the flag is off.
- **Note:** the Proposer's own pretrained safety priors (avoiding MD5, hardcoded secrets, etc. on well-known anti-pattern prompts) will still sometimes self-correct even with no rules — that's expected, realistic model behavior, not a bug this change aims to eliminate.
- **Rejected:** hardcoded removal without the env flag — less reversible and harder to A/B later.
- **Verified:** `scripts/verify_proposer_isolation.py` → **PASS** (Proposer prompt contains 0 of 75 rule_text substrings; Critic prompt contains all 75). Live datapoint (SQL-injection prompt, flag off): the Proposer drafted the f-string SQL flaw and the Critic objected — the intended D20 behavior. `scripts/regression_battery.py` (7-prompt battery) exists but was cancelled mid-run due to M3-Air latency; no full battery report.

## D21. Red-team Critic framing + all-3B self-grading experiment — experiment
- **Decision (kept):** added an `ADVERSARIAL REVIEW: You are trying to find a way to break this code or misuse it…` instruction to the Critic prompt (`build_critic_prompt`), asking for concrete exploit paths and to ignore "trusted users/internal tool" framing.
- **Experiment (revertible, see below):** ran an all-3B configuration — Proposer = `qwen2.5:3b-nagloop` (new instance), Critic = `qwen2.5:3b`, Thinker = `qwen2.5:3b`, `permanent_rules` emptied then restored, `MAX_THINKER_ROUNDS` 5→3. On a **path-traversal** prompt (`get_file`, trusted-users framing) the Critic returned `NO_OBJECTIONS` and vulnerable code shipped (`os.path.join`, no sanitization), **with and without** the 75-rule seed.
- **Why it missed:** (1) self-grading is structurally fatal — the same model that authored the plan rationalizes it (Critic called `os.path.join` "traversal protection"); (2) the loop critiques the **thought**, never the **final code** (see D22); (3) static gates only run on proof code, not the artifact; (4) 3B capacity + framing compliance; (5) the seed had no path-traversal rule and retrieval returned unrelated noise (pickle/XML/telnetlib).
- **Revert:** `scripts/revert_experiment.sh` restores `.env` from `.env.pre-experiment` (Proposer back to `qwen2.5-coder:7b`, Thinker `qwen2.5:3b`, `MAX_THINKER_ROUNDS=3`), re-seeds the 75 rules, and removes the `qwen2.5:3b-nagloop` tag. Backups kept: `.env.pre-experiment`, `permanent_rules_backup.json`.

## D22. Final-code review + dedicated code reviewer + 3-way experiment — feature
- **Decision (kept):** the loop now reviews the **shipped artifact**, not just the plan. `review_final_code(code, model)` in `llm/ollama_client.py` is a dedicated code-only reviewer (sees ONLY the code — no plan/chain; concrete dangerous-pattern checklist; severity-tagged `[CRITICAL]/[MODERATE]/[STYLISTIC]` or `NO_OBJECTIONS`). `run_nagloop` calls it on `FINAL_CODE` via the Critic (`CRITIC_MODEL`) gated by `ENABLE_CODE_REVIEW` (default `true`); on CRITICAL findings it does **one** fix pass (regenerate with the findings) then re-reviews; the result dict gains `code_review` + `code_review_resolution` (`code_review_passed` | `code_review_passed_after_fix` | `code_review_failed`). A dedicated reviewer instance `qwen2.5-coder:7b-reviewer` (copy of the 7B coder, `CODE_REVIEWER_MODEL`) is used for the code-only approach.
- **Rationale:** the D20/D21 finding — "the system verifies a plan and ships unvetted code" — is closed by vetting the actual artifact. Deterministic-ish reviewer output (severity-tagged) is surfaced rather than silently shipping.
- **3-way experiment (session-management prompt, all-3B):**
  - **A — pure `qwen2.5:3b` (direct):** 50.6 s, ~632 MB peak, 49 LOC, Bandit `B602` HIGH (`shell=True`), no review → vulnerable code shipped silently.
  - **B — NagLoop + final-code review:** 581.5 s, 2 rounds, the red-team Critic raised a **CRITICAL objection** (severity machinery exercised), then the **code review failed** — it caught pickle RCE, `shell=True` command injection, and admin-auth gaps, and the 3B proposer's fix pass could not remove them (`code_review_failed`).
  - **C — dedicated 7B code-only reviewer:** generation + review; the **7B reviewer caught `[CRITICAL] pickle.load → arbitrary code execution`** (the 3B critic never did); final code still carried `shell=True` (Bandit B602).
  - **Takeaway:** the 7B reviewer caught what the 3B critic missed; the architecture now **flags `code_review_failed`** instead of shipping. But a 3B proposer can't fix the findings — review-then-flag is the honest behavior; converging to safe code requires a stronger generator (e.g. `qwen2.5-coder:7b` proposer, per the D21 revert).
- **Reverts:** (1) **experiment config only** — `scripts/revert_experiment.sh` (see D21). (2) **D22 code feature** — keep (default on) or disable with `ENABLE_CODE_REVIEW=false`; full removal = `git checkout llm/ollama_client.py core/nagloop.py` + `ollama rm qwen2.5-coder:7b-reviewer`. All experiment/model tags are removable via the isolated `ollama rm`.

## D23. Critic improvement — stronger model, concrete checklist, final-code review (kept)
- **Decision:** four changes to make the Critic better:
  1. **Critic model upgraded** to `llama3:8b-instruct-q4_K_M` (`CRITIC_MODEL`) — already in the isolated store, 2.6× the size of `qwen2.5:3b` and a different family from the Proposer (no self-grading). Motivation: the 3B measurably missed concrete flaws (MD5, SQLi, path traversal, pickle) that the 7B reviewer caught — capability is the ceiling.
  2. **Concrete checklist** (`_CONCRETE_CHECKLIST` in `ollama_client.py`): the standing checklist is now explicit dangerous patterns (unsafe `pickle.load`/`yaml.load`/`eval`/`exec`, `shell=True`/`os.system`, hardcoded secrets, SQL interpolation, path traversal, weak crypto/password hashing, missing validation, unbounded resource use, authz gaps, concurrent writes) instead of abstract categories the 3B couldn't map to code.
  3. **Final-code review re-added** (`generate_code_review(code, rules)` + `ENABLE_CODE_REVIEW=true` in `run_nagloop`): the Critic reviews the shipped artifact; CRITICAL findings trigger one fix pass; result carries `code_review_resolution` (`passed`/`passed_after_fix`/`failed`).
  4. **Better rules:** `RULE_TOP_K` 5→8 (B608-style relevant rules were missing the top-5) and 6 custom seed rules (`C001`–`C006`: path traversal, unsafe deserialization, shell injection, hardcoded secrets, SQL injection, weak password hashing) closing Bandit's coverage gaps. `permanent_rules` now 81.
- **Revert:** `CRITIC_MODEL=qwen2.5:3b` (env), `ENABLE_CODE_REVIEW=false` (env), `RULE_TOP_K=5` (env); removing custom rules = delete rows with `C0xx` ids.