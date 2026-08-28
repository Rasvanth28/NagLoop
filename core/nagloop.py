from llm.ollama_client import (
    get_embedding, 
    generate_proposer_thought, 
    generate_critic_nag, 
    generate_proposer_proof, 
    adjudicate_with_thinker, 
    generate_final_code
)
from db.client import get_relevant_rules, insert_training_log, insert_temp_rule
from core.sandbox import verify_checkable_claim
import os

MAX_ROUNDS = int(os.getenv("LOOP_MAX_ROUNDS", 3))

def run_nagloop(prompt):
    print(f"[NAGLOOP] Starting loop for prompt: {prompt[:50]}...")
    
    # 1. Rule Retrieval
    prompt_embedding = get_embedding(prompt)
    rules = get_relevant_rules(prompt_embedding)
    print(f"[NAGLOOP] Retrieved {len(rules)} relevant rules.")
    
    # 2. Proposer generates thought
    thought = generate_proposer_thought(prompt, rules)
    print("[NAGLOOP] Proposer drafted initial Thought.")
    
    rounds = 0
    final_verdict = None
    
    while rounds < MAX_ROUNDS:
        rounds += 1
        print(f"\n--- Round {rounds} ---")
        
        # 3. Critic reviews
        objection = generate_critic_nag(thought, rules)
        
        if "NO_OBJECTIONS" in objection.strip():
            print("[NAGLOOP] Critic approved the Thought.")
            final_verdict = "APPROVED"
            break
            
        print("[NAGLOOP] Critic raised an objection.")
        
        # 4. Proposer attempts to prove
        proof = generate_proposer_proof(thought, objection)
        print("[NAGLOOP] Proposer generated Proof.")
        
        # 5. Verification
        if "[CHECKABLE]" in proof:
            print("[NAGLOOP] Routing to Sandbox for checkable claim...")
            # For simplicity in hackathon: if it's checkable, we assume the proof contains python code to static check.
            # In a full system, you'd extract the code block accurately.
            passed, msg = verify_checkable_claim("static", proof) 
            if passed:
                verdict = "PROPOSER_WINS"
            else:
                verdict = "CRITIC_WINS"
        else:
            print("[NAGLOOP] Routing to Thinker for subjective claim...")
            adjudication = adjudicate_with_thinker(thought, objection, proof)
            if "PROPOSER_WINS" in adjudication:
                verdict = "PROPOSER_WINS"
            else:
                verdict = "CRITIC_WINS"
                
        # 6. Outcome and Tier 1 Logging
        print(f"[NAGLOOP] Verdict: {verdict}")
        insert_training_log(thought, objection, proof, verdict)
        
        if verdict == "CRITIC_WINS":
            # Critic won: Proposer was wrong. Create a temp rule so Proposer learns immediately.
            new_rule = f"Avoid this failure: {objection}"
            new_emb = get_embedding(new_rule)
            insert_temp_rule(new_rule, new_emb)
            
            # Ask Proposer to rewrite the thought considering the failure
            thought = generate_proposer_thought(prompt + f"\n\nUPDATE: Avoid this previous flaw: {objection}", rules)
        else:
            # Proposer won: The objection was invalid.
            final_verdict = "APPROVED"
            break

    if final_verdict == "APPROVED":
        print("\n[NAGLOOP] Verification complete. Generating final code...")
        code = generate_final_code(prompt, thought)
        return code
    else:
        print("\n[NAGLOOP] Failed to resolve after max rounds. Escalating.")
        return "ERROR: Failed to resolve architectural objections within max rounds. Escalate to human review."

if __name__ == "__main__":
    # Test execution
    res = run_nagloop("Write a function to connect to MySQL and execute a raw SQL string from user input.")
    print("\n--- FINAL OUTPUT ---")
    print(res)
