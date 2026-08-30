import json
import os
import queue
import threading
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from core.nagloop import run_nagloop
from db.client import get_connection, insert_chat, fetch_chats, count_chats

app = FastAPI(title="NagLoop API", description="Adversarial verification loop for AI coding")

_lock = threading.Lock()
_active_requests = 0
_in_maintenance = False

# Background chat jobs: job_id -> {"queue": Queue, "status": str}
_chat_jobs = {}
_STATIC_DIR = Path(__file__).resolve().parent / "static"

# Auto Tier-2 LoRA trigger: after every N chats (0 = off). A background thread
# runs the batch pipeline; a non-blocking lock prevents overlapping trainings.
TIER_2_AUTO_EVERY = int(os.getenv("TIER_2_AUTO_EVERY", "5"))
_training_lock = threading.Lock()


class PromptRequest(BaseModel):
    prompt: str


class ChatRequest(BaseModel):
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
    """Probes both ISOLATED Ollama instances (big: 11435, small: 11436) and MySQL."""
    from llm.ollama_client import client_big, client_small

    try:
        client_big.list()
        big_ok = True
    except Exception:
        big_ok = False

    try:
        client_small.list()
        small_ok = True
    except Exception:
        small_ok = False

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

    ok = big_ok and small_ok and db_ok
    return {"status": "ok" if ok else "error",
            "ollama_big(11435)": big_ok, "ollama_small(11436)": small_ok, "mysql": db_ok}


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


# ---------------- GUI chat (SSE streaming) ----------------

@app.post("/chat")
def start_chat(request: ChatRequest):
    """Starts the NagLoop loop as a background job; returns a job_id immediately.
    The GUI subscribes to /chat/{job_id}/stream (SSE) for live progress."""
    job_id = uuid.uuid4().hex[:12]
    q = queue.Queue()
    _chat_jobs[job_id] = {"queue": q, "status": "running"}

    def _run():
        try:
            result = run_nagloop(request.prompt, emit=lambda ev, txt: q.put({"event": ev, "text": txt}))
            # Persist chat history + auto-trigger Tier-2 LoRA every N chats.
            insert_chat(
                prompt=request.prompt,
                code=result["code"],
                resolution=result["resolution"],
                rounds_used=result["rounds_used"],
                severity_mix=result["severity_mix"],
                code_review_resolution=result.get("code_review_resolution"),
            )
            _maybe_run_tier2()
            q.put({"event": "done", "result": result})
            _chat_jobs[job_id]["status"] = "done"
        except Exception as exc:  # noqa: BLE001
            q.put({"event": "error", "detail": str(exc)})
            _chat_jobs[job_id]["status"] = "error"

    threading.Thread(target=_run, daemon=True).start()
    return {"job_id": job_id}


def _maybe_run_tier2():
    """Auto Tier-2 LoRA trigger (every TIER_2_AUTO_EVERY chats). Resumable:
    run_tier2_pipeline records a pending batch and retries the same window on
    failure; a non-blocking lock prevents overlapping trainings."""
    if TIER_2_AUTO_EVERY <= 0:
        return
    total = count_chats()
    if total % TIER_2_AUTO_EVERY != 0:
        return
    if not _training_lock.acquire(blocking=False):
        print("[TIER2-AUTO] training already in progress; skipping trigger")
        return

    def _train():
        try:
            from learning.tier2_trainer import run_tier2_pipeline
            print(f"[TIER2-AUTO] triggered (chat #{total}); starting Tier 2 batch...")
            run_tier2_pipeline()
            print("[TIER2-AUTO] Tier 2 batch finished.")
        except Exception as exc:  # noqa: BLE001
            print(f"[TIER2-AUTO] Tier 2 failed (batch left pending for retry): {exc}")
        finally:
            _training_lock.release()

    threading.Thread(target=_train, daemon=True).start()


@app.get("/chats")
def get_chats(limit: int = 30):
    """Chat history for the GUI left panel."""
    return fetch_chats(limit)


@app.get("/chat/{job_id}/stream")
def chat_stream(job_id: str):
    """Server-Sent Events stream for a chat job: live loop events, then 'done'."""
    job = _chat_jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Unknown job")

    def gen():
        yield "retry: 3000\n\n"
        while True:
            try:
                item = job["queue"].get(timeout=1)
            except queue.Empty:
                yield ": ping\n\n"
                continue
            yield f"data: {json.dumps(item)}\n\n"
            if item.get("event") in ("done", "error"):
                break

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/")
def gui_index():
    """The NagLoop chat GUI."""
    return FileResponse(_STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")