import threading

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from core.nagloop import run_nagloop
from db.client import get_connection

app = FastAPI(title="NagLoop API", description="Adversarial verification loop for AI coding")

_lock = threading.Lock()
_active_requests = 0
_in_maintenance = False


class PromptRequest(BaseModel):
    prompt: str


class MaintenanceRequest(BaseModel):
    enabled: bool


@app.post("/prompt")
def submit_prompt(request: PromptRequest):
    """Submits a user prompt to the NagLoop."""
    global _active_requests
    with _lock:
        if _in_maintenance:
            raise HTTPException(status_code=503, detail="Server in maintenance (Tier 2 training in progress).")
        _active_requests += 1
    try:
        result = run_nagloop(request.prompt)
        status = "error" if str(result["code"]).startswith("ERROR") else "success"
        return {
            "status": status,
            "code": result["code"],
            "resolution": result["resolution"],
            "rounds_used": result["rounds_used"],
            "severity_mix": result["severity_mix"],
            "notes": result["notes"],
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        with _lock:
            _active_requests -= 1


@app.get("/rules")
def get_rules():
    """Returns the current active rules (both permanent and active temporary)."""
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("SELECT id, rule_text, version, created_at FROM permanent_rules")
        perm_rules = cursor.fetchall()

        cursor.execute("""
            SELECT id, rule_text, ttl, created_at
            FROM temp_rules
            WHERE folded_into_weights = FALSE AND ttl > NOW()
        """)
        temp_rules = cursor.fetchall()
    finally:
        cursor.close()
        conn.close()

    return {
        "permanent_rules": perm_rules,
        "temporary_rules": temp_rules,
    }


@app.get("/logs")
def get_training_logs(limit: int = 50):
    """Returns the recent adversarial conversations stored in the database."""
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT id, thought, objection, proof, verdict, claim_type, source, created_at "
            "FROM training_log ORDER BY created_at DESC LIMIT %s",
            (limit,),
        )
        logs = cursor.fetchall()
    finally:
        cursor.close()
        conn.close()

    return logs


@app.get("/health")
def health():
    """Probes the ISOLATED Ollama instance (from OLLAMA_HOST) and MySQL."""
    from llm.ollama_client import client

    try:
        client.list()
        ollama_ok = True
    except Exception:
        ollama_ok = False

    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT 1")
        cursor.fetchone()
        cursor.close()
        conn.close()
        db_ok = True
    except Exception:
        db_ok = False

    ok = ollama_ok and db_ok
    return {"status": "ok" if ok else "error", "ollama": ollama_ok, "mysql": db_ok}


@app.get("/maintenance")
def maintenance_status():
    """Tier 2 OOM guard: report serving activity + maintenance state."""
    with _lock:
        return {"in_maintenance": _in_maintenance, "active_requests": _active_requests}


@app.post("/maintenance")
def set_maintenance(request: MaintenanceRequest):
    """Toggle maintenance mode. While on, /prompt returns 503 so Tier 2
    training (Metal-heavy) never runs concurrently with serving."""
    global _in_maintenance
    with _lock:
        _in_maintenance = request.enabled
        state = {"in_maintenance": _in_maintenance, "active_requests": _active_requests}
    return state