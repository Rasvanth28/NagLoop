import json
import os
import time

import mysql.connector
import numpy as np
from dotenv import load_dotenv

load_dotenv()

DB_CONFIG = {
    "host": os.getenv("MYSQL_HOST", "localhost"),
    "user": os.getenv("MYSQL_USER", "root"),
    "password": os.getenv("MYSQL_PASSWORD", "password"),
    "database": os.getenv("MYSQL_DB", "nagloop"),
    "connection_timeout": int(os.getenv("MYSQL_TIMEOUT", "5")),
}
MYSQL_RETRIES = int(os.getenv("MYSQL_RETRIES", "3"))
MYSQL_BACKOFF = float(os.getenv("MYSQL_BACKOFF", "1.5"))

_SCHEMA_DIR = os.path.dirname(os.path.abspath(__file__))


def _call_with_retry(fn, *args, **kwargs):
    last_exc = None
    for attempt in range(MYSQL_RETRIES):
        try:
            return fn(*args, **kwargs)
        except (mysql.connector.Error, OSError) as exc:
            last_exc = exc
            if attempt < MYSQL_RETRIES - 1:
                time.sleep(MYSQL_BACKOFF ** attempt)
    raise last_exc


def get_connection():
    return mysql.connector.connect(**DB_CONFIG)


def _column_exists(cursor, table, column):
    cursor.execute(
        "SELECT COUNT(*) FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s",
        (table, column),
    )
    return cursor.fetchone()[0] > 0


def _add_column(cursor, table, column, ddl):
    # MySQL has no ADD COLUMN IF NOT EXISTS; check information_schema first.
    if not _column_exists(cursor, table, column):
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _ensure_tables(cursor):
    schema_path = os.path.join(_SCHEMA_DIR, "schema.sql")
    with open(schema_path, "r") as f:
        schema_sql = f.read()
    for statement in schema_sql.split(";"):
        if statement.strip() and not statement.strip().upper().startswith(("CREATE DATABASE", "USE")):
            cursor.execute(statement)


def init_db():
    """Idempotent: creates the DB + schema on fresh installs, then migrates
    any pre-existing tables to the current column set."""
    conn = mysql.connector.connect(
        host=DB_CONFIG["host"],
        user=DB_CONFIG["user"],
        password=DB_CONFIG["password"],
        connection_timeout=DB_CONFIG["connection_timeout"],
    )
    cursor = conn.cursor()
    cursor.execute(f"CREATE DATABASE IF NOT EXISTS {DB_CONFIG['database']}")
    conn.commit()
    cursor.execute(f"USE {DB_CONFIG['database']}")
    _ensure_tables(cursor)
    conn.commit()
    cursor.close()
    conn.close()

    migrate_db()


def migrate_db():
    """Adds columns/tables missing from pre-existing databases (resumable)."""
    conn = get_connection()
    cursor = conn.cursor()

    _add_column(cursor, "training_log", "claim_type", "VARCHAR(32) DEFAULT 'SUBJECTIVE'")
    _add_column(cursor, "training_log", "source", "VARCHAR(16) DEFAULT 'live'")
    _add_column(cursor, "training_log", "batch_id", "VARCHAR(32) DEFAULT NULL")
    _add_column(cursor, "training_log", "ground_truth_verdict", "VARCHAR(32) DEFAULT NULL")
    _add_column(cursor, "training_log", "ground_truth_source", "VARCHAR(32) DEFAULT NULL")
    _add_column(cursor, "training_log", "injected_rule_ids", "JSON DEFAULT NULL")
    _add_column(cursor, "training_log", "severity", "VARCHAR(16) DEFAULT NULL")
    _add_column(cursor, "training_log", "resolution_type", "VARCHAR(16) DEFAULT 'converged'")
    _add_column(cursor, "temp_rules", "folded_batch_id", "VARCHAR(32) DEFAULT NULL")
    _add_column(cursor, "permanent_rules", "version", "INT NOT NULL DEFAULT 1")

    _ensure_tables(cursor)
    conn.commit()
    cursor.close()
    conn.close()


def cosine_similarity(v1, v2):
    dot_product = np.dot(v1, v2)
    norm_v1 = np.linalg.norm(v1)
    norm_v2 = np.linalg.norm(v2)
    if norm_v1 == 0 or norm_v2 == 0:
        return 0.0
    return dot_product / (norm_v1 * norm_v2)


def get_relevant_rules(prompt_embedding, top_k=None):
    """Fetches rules from both permanent_rules and unfolded temp_rules,
    calculates cosine similarity in Python (since MySQL lacks pgvector),
    and returns the top_k most relevant rules.
    """
    if top_k is None:
        top_k = int(os.getenv("RULE_TOP_K", "8"))

    conn = get_connection()
    cursor = conn.cursor(dictionary=True)

    all_rules = []

    cursor.execute("SELECT id, rule_text, embedding FROM permanent_rules")
    for row in cursor.fetchall():
        row["type"] = "permanent"
        row["embedding"] = json.loads(row["embedding"])
        all_rules.append(row)

    cursor.execute("""
        SELECT id, rule_text, embedding
        FROM temp_rules
        WHERE folded_into_weights = FALSE AND ttl > NOW()
    """)
    for row in cursor.fetchall():
        row["type"] = "temp"
        row["embedding"] = json.loads(row["embedding"])
        all_rules.append(row)

    cursor.close()
    conn.close()

    prompt_vec = np.array(prompt_embedding)
    for rule in all_rules:
        rule_vec = np.array(rule["embedding"])
        rule["similarity"] = cosine_similarity(prompt_vec, rule_vec)

    all_rules.sort(key=lambda x: x["similarity"], reverse=True)

    return all_rules[:top_k]


def insert_training_log(
    thought,
    objection,
    proof,
    verdict,
    claim_type="SUBJECTIVE",
    source="live",
    injected_rule_ids=None,
    ground_truth_verdict=None,
    ground_truth_source=None,
    severity=None,
    resolution_type="converged",
):
    def _insert():
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO training_log (thought, objection, proof, verdict, claim_type, source,
                                      injected_rule_ids, ground_truth_verdict, ground_truth_source,
                                      severity, resolution_type)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                thought,
                objection,
                proof,
                verdict,
                claim_type,
                source,
                json.dumps(injected_rule_ids or []),
                ground_truth_verdict,
                ground_truth_source,
                severity,
                resolution_type,
            ),
        )
        conn.commit()
        cursor.close()
        conn.close()

    _call_with_retry(_insert)


def insert_loop_run(prompt, resolution_type, rounds_used, severity_mix):
    """Per-request loop outcome tracker (converged AND forced-stop requests).
    NOT used by Tier 2; feeds the diagnostics report (scripts/report_diagnostics.py)."""
    def _insert():
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO loop_runs (prompt, resolution_type, rounds_used, severity_mix)
            VALUES (%s, %s, %s, %s)
            """,
            (prompt, resolution_type, rounds_used, json.dumps(severity_mix or {})),
        )
        conn.commit()
        cursor.close()
        conn.close()

    _call_with_retry(_insert)


# --- Chat history (GUI left panel + Tier-2 auto-trigger counter) ---

def insert_chat(prompt, code, resolution, rounds_used, severity_mix, code_review_resolution=None):
    def _insert():
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO chat_history (prompt, code, resolution, rounds_used, severity_mix, code_review_resolution)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (prompt, code, resolution, rounds_used, json.dumps(severity_mix or {}), code_review_resolution),
        )
        conn.commit()
        cursor.close()
        conn.close()

    _call_with_retry(_insert)


def fetch_chats(limit=30):
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute(
        "SELECT id, prompt, code, resolution, rounds_used, severity_mix, code_review_resolution, created_at "
        "FROM chat_history ORDER BY id DESC LIMIT %s",
        (limit,),
    )
    rows = cursor.fetchall()
    cursor.close()
    conn.close()
    return rows


def count_chats():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM chat_history")
    n = cursor.fetchone()[0]
    cursor.close()
    conn.close()
    return n


def insert_temp_rule(rule_text, embedding, ttl_days=None):
    if ttl_days is None:
        ttl_days = int(os.getenv("TEMP_RULE_TTL_DAYS", "7"))

    def _insert():
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO temp_rules (rule_text, embedding, ttl)
            VALUES (%s, %s, DATE_ADD(NOW(), INTERVAL %s DAY))
            """,
            (rule_text, json.dumps(embedding), ttl_days),
        )
        conn.commit()
        cursor.close()
        conn.close()

    _call_with_retry(_insert)


def promote_rule_to_permanent(rule_text, embedding):
    """Upserts a temp rule into permanent_rules, incrementing `version` on
    re-promotion instead of overwriting (decisions.md D6 / logic-fix #4)."""
    def _promote():
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO permanent_rules (rule_text, embedding, version)
            VALUES (%s, %s, 1)
            ON DUPLICATE KEY UPDATE embedding = VALUES(embedding), version = version + 1
            """,
            (rule_text, json.dumps(embedding)),
        )
        conn.commit()
        cursor.close()
        conn.close()

    _call_with_retry(_promote)


# --- Eval harness helpers ---

def create_eval_run(run_id, mode, dataset, tags_pinned=None, model_versions=None):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO eval_runs (run_id, mode, dataset, tags_pinned, model_versions)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (run_id, mode, dataset, json.dumps(tags_pinned or {}), json.dumps(model_versions or {})),
    )
    conn.commit()
    cursor.close()
    conn.close()


def finish_eval_run(run_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE eval_runs SET finished_at = NOW() WHERE run_id = %s", (run_id,))
    conn.commit()
    cursor.close()
    conn.close()


def log_eval_result(run_id, prompt_id, mode, code, critic_verdict, verdict, metrics=None, ground_truth=None, confidence=None):
    def _insert():
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO eval_log (run_id, prompt_id, mode, code, critic_verdict, verdict, metrics, ground_truth, confidence)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (run_id, prompt_id, mode, code, critic_verdict, verdict, json.dumps(metrics or {}), ground_truth, confidence),
        )
        conn.commit()
        cursor.close()
        conn.close()

    _call_with_retry(_insert)


def fetch_unlabeled_logs(limit=20):
    """Rows awaiting a human ground-truth label (used by eval --label)."""
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute(
        """
        SELECT id, thought, objection, proof, verdict
        FROM training_log
        WHERE ground_truth_verdict IS NULL
        ORDER BY id ASC
        LIMIT %s
        """,
        (limit,),
    )
    rows = cursor.fetchall()
    cursor.close()
    conn.close()
    return rows


def set_ground_truth(log_id, verdict, source="human_review"):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE training_log SET ground_truth_verdict = %s, ground_truth_source = %s WHERE id = %s",
        (verdict, source, log_id),
    )
    conn.commit()
    cursor.close()
    conn.close()