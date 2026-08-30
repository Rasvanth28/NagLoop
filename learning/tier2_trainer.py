import datetime
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from db.client import get_connection  # noqa: E402
from llm.ollama_client import client  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _find_tool(name):
    """Locate a CLI tool, preferring the active venv's bin over PATH."""
    venv_bin = os.path.join(os.path.dirname(sys.executable), name)
    if os.path.isfile(venv_bin) and os.access(venv_bin, os.X_OK):
        return venv_bin
    return shutil.which(name)


def _mlx_env():
    """Env for mlx subprocesses.

    mlx's C++ core dlopens libmpi and ABORTS on non-OpenMPI (anaconda ships
    MPICH, which makes mlx_lm.lora SIGABRT after training). Pointing
    MLX_MPI_LIBNAME at a non-existent library makes dlopen fail cleanly and mlx
    run single-process (no MPI). Override by setting MLX_MPI_LIBNAME yourself
    if you have real OpenMPI.
    """
    env = dict(os.environ)
    env.setdefault("MLX_MPI_LIBNAME", "/nonexistent/libmpi.dylib" if sys.platform == "darwin" else "/nonexistent/libmpi.so")
    return env

BATCH_SIZE = int(os.getenv("TIER_2_BATCH_SIZE", "15"))
MIN_LOGS = int(os.getenv("TIER_2_MIN_LOGS", "5"))
ITERS = int(os.getenv("TIER_2_ITERS", "100"))
LEARNING_RATE = os.getenv("TIER_2_LR", "1e-5")

BASE_MODEL_PATH = os.path.join(ROOT, "models", "Qwen2.5-3B-Instruct")
ADAPTER_PATH = os.path.join(ROOT, "adapters", "qwen_critic_adapter")
FUSED_MODEL_PATH = os.path.join(ROOT, "models", "qwen_critic_fused")
DATA_DIR = os.path.join(ROOT, "learning")
TRAIN_JSONL = os.path.join(DATA_DIR, "train.jsonl")


def _get_bookmark(conn):
    """Last fully-processed log id (max log_max_id across 'done' batches)."""
    cursor = conn.cursor()
    cursor.execute(
        "SELECT COALESCE(MAX(log_max_id), 0) FROM training_batches WHERE status = 'done'"
    )
    row = cursor.fetchone()
    cursor.close()
    return row[0] or 0


def fetch_training_data():
    """Forward-window fetch of live (non-eval) logs past the bookmark.

    Pending/failed batches keep their window pending, so a re-run retries the
    same rows instead of skipping or re-training overlapping windows.
    """
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    bookmark = _get_bookmark(conn)
    cursor.execute(
        """
        SELECT id, thought, objection, proof, verdict
        FROM training_log
        WHERE source = 'live' AND id > %s
        ORDER BY id ASC
        LIMIT %s
        """,
        (bookmark, BATCH_SIZE),
    )
    logs = cursor.fetchall()
    cursor.close()
    conn.close()
    return logs


def create_batch(logs):
    """Record a 'pending' batch so it owns a unique, retryable window."""
    if not logs:
        return None
    batch_id = f"b{datetime.datetime.now().strftime('%Y%m%d%H%M%S%f')}"
    log_ids = [log["id"] for log in logs]

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO training_batches (batch_id, log_min_id, log_max_id, status)
        VALUES (%s, %s, %s, 'pending')
        """,
        (batch_id, logs[0]["id"], logs[-1]["id"]),
    )
    cursor.executemany(
        "UPDATE training_log SET batch_id = %s WHERE id = %s",
        [(batch_id, i) for i in log_ids],
    )
    conn.commit()
    cursor.close()
    conn.close()
    return batch_id


def format_dataset(logs):
    """Format CRITIC_WINS logs into a JSONL training set for the Critic."""
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(TRAIN_JSONL, "w") as f:
        for log in logs:
            if log["verdict"] == "CRITIC_WINS":
                text = (
                    "<|im_start|>system\nYou are the Critic. Find flaws in the thought.<|im_end|>\n"
                    f"<|im_start|>user\nThought:\n{log['thought']}<|im_end|>\n"
                    f"<|im_start|>assistant\n{log['objection']}<|im_end|>"
                )
                f.write(json.dumps({"text": text}) + "\n")
    return TRAIN_JSONL


def run_mlx_training(dataset_path):
    print("[TIER 2] Starting MLX LoRA Training...")
    cmd = [
        _find_tool("mlx_lm.lora"),
        "--model", BASE_MODEL_PATH,
        "--train",
        "--data", DATA_DIR,
        "--iters", str(ITERS),
        "--adapter-path", ADAPTER_PATH,
        "--batch-size", "1",
        "--learning-rate", LEARNING_RATE,
        "--seed", "0",
    ]
    subprocess.run(cmd, check=True, env=_mlx_env())
    print("[TIER 2] Training complete. Adapter saved.")


def fuse_model():
    """Fuse the LoRA adapter into the base weights, then ensure the output dir
    carries the tokenizer/config files `ollama create` requires."""
    print("[TIER 2] Fusing adapter into base model...")
    cmd = [
        _find_tool("mlx_lm.fuse"),
        "--model", BASE_MODEL_PATH,
        "--adapter-path", ADAPTER_PATH,
        "--save-path", FUSED_MODEL_PATH,
    ]
    subprocess.run(cmd, check=True, env=_mlx_env())

    for name in ("config.json", "tokenizer.json", "tokenizer_config.json", "tokenizer.model"):
        src = os.path.join(BASE_MODEL_PATH, name)
        dst = os.path.join(FUSED_MODEL_PATH, name)
        if os.path.exists(src) and not os.path.exists(dst):
            shutil.copy2(src, dst)

    print(f"[TIER 2] Fused model saved to {FUSED_MODEL_PATH}")


def update_ollama_model(version_tag):
    """Register a versioned model in the ISOLATED Ollama store via the python
    client (host from env) — never the shared ~/.ollama.

    ollama 0.6.x `create` takes `files` (filename -> server path) instead of a
    Modelfile string; the fused safetensors dir (weights + config + tokenizer)
    is uploaded as the model's files."""
    print(f"[TIER 2] Updating isolated Ollama with new model: {version_tag}")
    files = {
        name: os.path.join(FUSED_MODEL_PATH, name)
        for name in os.listdir(FUSED_MODEL_PATH)
        if os.path.isfile(os.path.join(FUSED_MODEL_PATH, name))
    }
    if not files:
        raise FileNotFoundError(f"No model files found in {FUSED_MODEL_PATH}")
    client.create(model=version_tag, files=files)
    print(f"[TIER 2] Model {version_tag} registered in isolated Ollama.")


def mark_rules_as_folded(version_tag, batch_id):
    """Fold ONLY the temp_rules that came from this batch's objections
    (decisions.md D6) — never unrelated unfolded rules."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        UPDATE temp_rules tr
        JOIN training_log tl ON tr.rule_text = CONCAT('Avoid this failure: ', tl.objection)
        SET tr.folded_into_weights = TRUE,
            tr.adapter_version = %s,
            tr.folded_batch_id = %s
        WHERE tr.folded_into_weights = FALSE AND tl.batch_id = %s
        """,
        (version_tag, batch_id, batch_id),
    )
    conn.commit()
    cursor.close()
    conn.close()
    print(f"[TIER 2] Temp rules for batch {batch_id} folded under {version_tag}.")


def _finish_batch(batch_id, version_tag):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE training_batches SET status = 'done', adapter_tag = %s, trained_at = NOW() WHERE batch_id = %s",
        (version_tag, batch_id),
    )
    conn.commit()
    cursor.close()
    conn.close()


def run_tier2_pipeline():
    logs = fetch_training_data()
    if len(logs) < MIN_LOGS:
        print(f"[TIER 2] Only {len(logs)} new logs; need at least {MIN_LOGS}. Skipping.")
        return

    batch_id = create_batch(logs)
    if batch_id is None:
        return

    dataset_path = format_dataset(logs)

    try:
        run_mlx_training(dataset_path)
        fuse_model()

        version_tag = f"nagloop-critic:v{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}"
        update_ollama_model(version_tag)
        mark_rules_as_folded(version_tag, batch_id)
        _finish_batch(batch_id, version_tag)

        print(f"\n[SUCCESS] Tier 2 Learning Loop complete! New Critic is live: {version_tag}")
    except Exception as exc:  # noqa: BLE001 - batch stays pending; rerun retries the same window
        print(f"[ERROR] Tier 2 Pipeline failed; batch {batch_id} left pending for retry: {exc}")
        raise


if __name__ == "__main__":
    run_tier2_pipeline()