# NagLoop

![Python](https://img.shields.io/badge/Python-3.10+-blue.svg)
![FastAPI](https://img.shields.io/badge/FastAPI-0.100+-green.svg)
![Ollama](https://img.shields.io/badge/Ollama-isolated-orange.svg)
![MLX](https://img.shields.io/badge/MLX-Apple%20Silicon-lightgrey.svg)
![License](https://img.shields.io/badge/License-MIT-blue.svg)

## Abstract
NagLoop is a localized, multi-agent AI framework designed to preemptively verify and validate reasoning before generating source code. By enforcing a rigorous "Proposer-Critic-Thinker" adversarial loop combined with real-time LoRA-based dynamic adaptations, it significantly reduces the incidence of logically flawed or insecure code artifacts typical in ungoverned large language models.

## Architecture & Pipeline
The core methodology relies on an adversarial separation of concerns to avoid self-grading bias during generation:
1. **Proposer Phase:** The primary language model (`qwen2.5-coder:7b`) constructs a logical "Thought" or execution plan, explicitly deferring code generation.
2. **Critic Phase:** A smaller, specialized critique model (`qwen2.5:3b`) evaluates the proposal against dynamically injected constraints and static rules, surfacing potential flaws or security vulnerabilities.
3. **Thinker Adjudication:** Contentions are routed to a verification module (`llama3:8b-instruct`), which evaluates verifiable claims through isolated sandboxed execution or deterministic static analysis, whilst arbitrating subjective arguments computationally.
4. **Iterative Learning & LoRA Retraining:** Successful adjudications trigger a two-tiered learning mechanism. Tier 1 applies immediate in-context corrections via a database-backed rule injector. Tier 2 performs an asynchronous batch retraining of the critic model using Apple's MLX-LM for hardware-accelerated LoRA weight fusion.
5. **Code Emission:** Strict code generation occurs only upon complete resolution of the adversarial loop, ensuring robust and validated output.

## Tech Stack
- **Inference Engine:** Dedicated, isolated local instance of Ollama serving models (Qwen2.5-Coder, Qwen2.5, Llama3).
- **Application Layer:** FastAPI and Uvicorn for asynchronous API serving and orchestration.
- **Model Training (LoRA):** MLX-LM optimized for Apple Silicon (M3 architecture), bypassing CUDA dependencies.
- **Persistence Layer:** MySQL handling multi-tiered rule sets and training telemetry, integrated with semantic search via `nomic-embed-text`.
- **Security & Sandboxing:** Native macOS `sandbox-exec` profiles combined with subprocess `rlimit` resource capping for verifiable executions.

## Getting Started

### Prerequisites
- macOS Apple Silicon (M1/M2/M3)
- Python 3.10+
- MySQL Server
- Ollama (installed locally)

### Installation & Execution
1. **Clone the repository:**
   ```bash
   git clone https://github.com/Rasvanth28/NagLoop.git
   cd NagLoop
   ```

2. **Environment Setup:**
   ```bash
   python3 -m venv venv && source venv/bin/activate
   pip install -r requirements.txt
   cp .env.example .env
   # Update .env with your MySQL credentials
   ```

3. **Initialize Database & Models:**
   ```bash
   python3 -c "from db.client import init_db; init_db()"
   ./scripts/setup_models.sh
   ```
   *Note: This script safely imports models into an isolated, project-local `.ollama` store on port `11435` to avoid contaminating global model states.*

4. **Run the API:**
   ```bash
   uvicorn api.main:app --reload
   ```

5. **Test the Loop:**
   ```bash
   # Stream a prompt directly to trigger the Proposer -> Critic -> Thinker loop
   printf 'Write a secure user authentication system' | ./scripts/chat.sh
   ```
   Alternatively, access the interactive documentation at `http://127.0.0.1:8000/docs`.