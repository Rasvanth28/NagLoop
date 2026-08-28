import ollama
import os
from dotenv import load_dotenv

load_dotenv()

PROPOSER_MODEL = "qwen2.5-coder:7b"
CRITIC_MODEL = "qwen2.5:3b" # Base critic, can be swapped with LoRA version tag later
THINKER_MODEL = "llama3:8b-instruct-q4_K_M"
EMBEDDER_MODEL = "nomic-embed-text"

client = ollama.Client(host=os.getenv("OLLAMA_HOST", "http://localhost:11434"))

def get_embedding(text):
    response = client.embeddings(model=EMBEDDER_MODEL, prompt=text)
    return response['embedding']

def generate_proposer_thought(prompt, rules):
    rules_text = "\n".join([f"- {r['rule_text']}" for r in rules])
    system_prompt = f"""You are the Proposer. Your job is to draft a logical architectural plan or 'Thought' to solve the user's prompt.
DO NOT WRITE ANY ACTUAL CODE YET. Only explain your plan, architecture, and logic.
You MUST adhere to the following rules:
{rules_text}
"""
    response = client.generate(
        model=PROPOSER_MODEL,
        prompt=prompt,
        system=system_prompt
    )
    return response['response']

def generate_critic_nag(thought, rules):
    rules_text = "\n".join([f"- {r['rule_text']}" for r in rules])
    system_prompt = f"""You are the Critic. Your job is to review the following 'Thought' against these strict rules:
{rules_text}
If there are any violations, security flaws, or logical errors, list them clearly as OBJECTIONS.
If everything is perfect, reply with exactly: 'NO_OBJECTIONS'.
"""
    response = client.generate(
        model=CRITIC_MODEL,
        prompt=thought,
        system=system_prompt
    )
    return response['response']

def generate_proposer_proof(thought, objection):
    system_prompt = """You are the Proposer. The Critic has raised an objection to your plan.
You must defend your design. Respond with a clear PROOF explaining why the objection is invalid or how your plan safely handles it.
Categorize your claim at the very beginning of your response as either [CHECKABLE] (can be tested via code execution/static analysis) or [SUBJECTIVE] (a design pattern or logical argument).
"""
    prompt = f"Original Thought:\n{thought}\n\nCritic's Objection:\n{objection}\n\nProvide your PROOF:"
    response = client.generate(
        model=PROPOSER_MODEL,
        prompt=prompt,
        system=system_prompt
    )
    return response['response']

def adjudicate_with_thinker(thought, objection, proof):
    system_prompt = """You are the Thinker, an impartial judge. 
The Proposer and Critic are arguing. Read the Thought, the Objection, and the Proof.
Decide who is logically correct. 
Reply starting with exactly 'VERDICT: PROPOSER_WINS' or 'VERDICT: CRITIC_WINS', followed by a brief justification.
"""
    prompt = f"Thought:\n{thought}\n\nObjection:\n{objection}\n\nProof:\n{proof}"
    response = client.generate(
        model=THINKER_MODEL,
        prompt=prompt,
        system=system_prompt
    )
    return response['response']

def generate_final_code(prompt, verified_thought):
    system_prompt = "You are an expert coder. Now that your plan has been verified, output the exact code to solve the user prompt. Follow your verified plan strictly."
    full_prompt = f"Original Prompt: {prompt}\n\nVerified Plan:\n{verified_thought}\n\nGenerate the code:"
    response = client.generate(
        model=PROPOSER_MODEL,
        prompt=full_prompt,
        system=system_prompt
    )
    return response['response']
