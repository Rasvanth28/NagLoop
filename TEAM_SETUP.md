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

## 6. Tier 2 Learning Loop (Phase 4)

The core loop automatically writes arguments to the `training_log` table. Once you have accumulated enough data (where the Critic correctly found flaws), you can run the background MLX trainer to bake these corrections into the weights.

To trigger the LoRA fine-tuning:
```bash
python3 learning/tier2_trainer.py
```

**What this script does:**
1. Pulls unresolved logs from MySQL.
2. Fine-tunes an MLX LoRA adapter on `Qwen2.5-3B-Instruct` using Apple Metal.
3. Fuses the adapter into the base weights.
4. Auto-generates an Ollama `Modelfile` and hot-swaps the model with a new version tag (e.g., `qwen2.5:critic-v20260829`).
5. Marks the corresponding `temp_rules` as folded in the database.
