# NagLoop

NagLoop is a multi-agent AI coding system that enforces adversarial verification before generating code. It uses a "Proposer -> Critic -> Thinker" loop to ensure code plans are sound, secure, and adhere to injected rules before the code is actually written.

## Architecture

- **Proposer (`qwen2.5-coder:7b`)**: Drafts a logical plan/thought.
- **Critic (`qwen2.5:3b`)**: Nags and finds flaws in the thought based on injected rules.
- **Thinker (`llama3:8b-instruct`)**: Adjudicates arguments between the Proposer and Critic.
- **Embedder (`nomic-embed-text`)**: Converts prompts and rules into vectors for semantic retrieval.

## Setup

1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Download models:
   ```bash
   ./scripts/setup_models.sh
   ```
3. Set up the database:
   Copy `.env.example` to `.env` and fill in your MySQL credentials.
