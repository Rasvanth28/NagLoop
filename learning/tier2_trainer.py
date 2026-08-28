import os
import json
import subprocess
import datetime
from db.client import get_connection

BATCH_SIZE = int(os.getenv("TIER_2_BATCH_SIZE", 15))
BASE_MODEL_PATH = "models/Qwen2.5-3B-Instruct"  # Downloaded via setup_models.sh
ADAPTER_PATH = "adapters/qwen_critic_adapter"
FUSED_MODEL_PATH = "models/qwen_critic_fused"

def fetch_training_data():
    """Fetches recent training logs that haven't been folded into weights yet."""
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    # We fetch logs that correspond to active temp_rules (simplified for hackathon)
    # A robust system would track which logs explicitly belong to which adapter version.
    cursor.execute("SELECT id, thought, objection, proof, verdict FROM training_log ORDER BY id DESC LIMIT %s", (BATCH_SIZE,))
    logs = cursor.fetchall()
    cursor.close()
    conn.close()
    return logs

def format_dataset(logs, output_path="learning/train.jsonl"):
    """
    Formats the logs into a JSONL dataset for MLX LoRA training.
    We train the Critic to generate the correct 'Objection' based on the 'Thought'.
    """
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w") as f:
        for log in logs:
            # We only want to train on logs where the Critic found a valid flaw (Critic won)
            # or where we want to reinforce its behavior.
            if log['verdict'] == 'CRITIC_WINS':
                # Prompt format for Qwen
                text = f"<|im_start|>system\nYou are the Critic. Find flaws in the thought.<|im_end|>\n<|im_start|>user\nThought:\n{log['thought']}<|im_end|>\n<|im_start|>assistant\n{log['objection']}<|im_end|>"
                f.write(json.dumps({"text": text}) + "\n")
    return output_path

def run_mlx_training(dataset_path):
    """Runs MLX LoRA training via subprocess to manage Metal memory cleanly."""
    print("[TIER 2] Starting MLX LoRA Training...")
    
    # We use a short training run for the hackathon (few iterations)
    cmd = [
        "mlx_lm.lora",
        "--model", BASE_MODEL_PATH,
        "--train",
        "--data", os.path.dirname(dataset_path),
        "--iters", "100", 
        "--adapter-path", ADAPTER_PATH
    ]
    
    subprocess.run(cmd, check=True)
    print("[TIER 2] Training complete. Adapter saved.")

def fuse_model():
    """Fuses the LoRA adapter into the base model weights."""
    print("[TIER 2] Fusing adapter into base model...")
    cmd = [
        "mlx_lm.fuse",
        "--model", BASE_MODEL_PATH,
        "--adapter-path", ADAPTER_PATH,
        "--save-path", FUSED_MODEL_PATH
    ]
    subprocess.run(cmd, check=True)
    print(f"[TIER 2] Fused model saved to {FUSED_MODEL_PATH}")

def update_ollama_model(version_tag):
    """
    Creates a new Ollama model directly from the fused safetensors.
    This avoids needing llama.cpp for GGUF conversion, as Ollama natively supports safetensors!
    """
    print(f"[TIER 2] Updating Ollama with new model: {version_tag}...")
    modelfile_content = f"FROM {os.path.abspath(FUSED_MODEL_PATH)}\n"
    
    modelfile_path = "Modelfile.critic"
    with open(modelfile_path, "w") as f:
        f.write(modelfile_content)
        
    cmd = ["ollama", "create", version_tag, "-f", modelfile_path]
    subprocess.run(cmd, check=True)
    print(f"[TIER 2] Model {version_tag} successfully loaded into Ollama.")

def mark_rules_as_folded(version_tag):
    """Marks active temp_rules as folded into the new adapter version."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        UPDATE temp_rules 
        SET folded_into_weights = TRUE, adapter_version = %s
        WHERE folded_into_weights = FALSE
    """, (version_tag,))
    conn.commit()
    cursor.close()
    conn.close()
    print(f"[TIER 2] Temp rules marked as folded under {version_tag}.")

def run_tier2_pipeline():
    logs = fetch_training_data()
    if len(logs) < 5:
        print("[TIER 2] Not enough data to train. Skipping.")
        return
        
    dataset_path = format_dataset(logs)
    
    try:
        run_mlx_training(dataset_path)
        fuse_model()
        
        # Generate a unique version tag like qwen2.5:critic-v20260829
        date_str = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
        version_tag = f"qwen2.5:critic-v{date_str}"
        
        update_ollama_model(version_tag)
        mark_rules_as_folded(version_tag)
        
        print(f"\n[SUCCESS] Tier 2 Learning Loop complete! New Critic is live: {version_tag}")
        
    except subprocess.CalledProcessError as e:
        print(f"[ERROR] Tier 2 Pipeline failed during execution: {e}")

if __name__ == "__main__":
    run_tier2_pipeline()
