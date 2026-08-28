# NagLoop — Team Setup Guide

Welcome to the backend backbone of NagLoop! The core adversarial loop (Proposer -> Critic -> Thinker -> Verification) and the FastAPI serving layer are fully implemented. 

Since the LLMs take up several gigabytes (around ~4.7 GB total) and require some local DB configuration, follow this guide to get your local environment running.

## 1. Prerequisites
You need the following installed on your Mac:
- **Python 3.9+**
- **Ollama** (The Mac app or CLI)
- **MySQL** (via Homebrew: `brew install mysql`)

## 2. Environment Setup
Clone the repository and set up your virtual environment:
```bash
git clone <your-repo-url>
cd NagLoop
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## 3. Configuration & Database
1. Copy the environment variables template:
   ```bash
   cp .env.example .env
   ```
2. Update the `.env` file with your local MySQL `root` password.
3. If you haven't created the database yet, log into MySQL (`mysql -u root -p`) and run:
   ```sql
   CREATE DATABASE nagloop;
   ```
4. Initialize the database schema (this creates the `permanent_rules`, `temp_rules`, and `training_log` tables):
   ```bash
   python3 -c "from db.client import init_db; init_db()"
   ```

## 4. Download the Models (Warning: Large Download)
The core loop requires four specific models to run via Ollama. Run the setup script to pull them:
```bash
./scripts/setup_models.sh
```
*(Note: This script will download ~4.7 GB of model weights. Make sure you have a stable connection).*

## 5. Run the Server
Once everything is downloaded and configured, start the FastAPI server:
```bash
uvicorn api.main:app --reload
```
You can now visit `http://127.0.0.1:8000/docs` to test the API endpoints interactively. Submit a prompt to `POST /prompt` to watch the Proposer and Critic fight it out!

---

## What's Left to Build? (Next Steps for the Team)

The core loop works, but we still need to build the **Phase 4: Tier 2 Learning Loop**. 
Currently, the system successfully writes the arguments to the `training_log` table in MySQL.

**The next features to implement are:**
1. **The MLX Trainer (`learning/tier2_trainer.py`):** A background script that triggers every 15-20 logs, pulls the data from MySQL, and uses Apple's `mlx-lm` to train a LoRA adapter on the HF `Qwen2.5-3B-Instruct` model.
2. **Model Hot-Swapping:** Logic to convert the trained MLX adapter to GGUF format and load it back into Ollama as a new version tag (e.g., `qwen2.5:critic-v2`).
3. **Frontend (Optional):** A simple UI to chat with the system instead of using the FastAPI Swagger docs.
