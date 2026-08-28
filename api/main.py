from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from core.nagloop import run_nagloop
from db.client import get_connection

app = FastAPI(title="NagLoop API", description="Adversarial verification loop for AI coding")

class PromptRequest(BaseModel):
    prompt: str

@app.post("/prompt")
def submit_prompt(request: PromptRequest):
    """
    Submits a user prompt to the NagLoop.
    The system will retrieve rules, generate a thought, critique it, adjudicate, and return final code.
    """
    try:
        final_code = run_nagloop(request.prompt)
        return {"status": "success", "code": final_code}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/rules")
def get_rules():
    """
    Returns the current active rules (both permanent and active temporary).
    """
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    
    cursor.execute("SELECT id, rule_text, created_at FROM permanent_rules")
    perm_rules = cursor.fetchall()
    
    cursor.execute("SELECT id, rule_text, ttl, created_at FROM temp_rules WHERE folded_into_weights = FALSE")
    temp_rules = cursor.fetchall()
    
    cursor.close()
    conn.close()
    
    return {
        "permanent_rules": perm_rules,
        "temporary_rules": temp_rules
    }

@app.get("/logs")
def get_training_logs(limit: int = 50):
    """
    Returns the recent adversarial conversations (Proposer vs Critic) stored in the database.
    Useful for seeing how the loop resolved arguments.
    """
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    
    cursor.execute("SELECT id, thought, objection, proof, verdict, created_at FROM training_log ORDER BY created_at DESC LIMIT %s", (limit,))
    logs = cursor.fetchall()
    
    cursor.close()
    conn.close()
    
    return logs
