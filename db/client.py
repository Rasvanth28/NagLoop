import os
import json
import numpy as np
import mysql.connector
from dotenv import load_dotenv

load_dotenv()

def get_connection():
    return mysql.connector.connect(
        host=os.getenv("MYSQL_HOST", "localhost"),
        user=os.getenv("MYSQL_USER", "root"),
        password=os.getenv("MYSQL_PASSWORD", "password"),
        database=os.getenv("MYSQL_DB", "nagloop")
    )

def init_db():
    conn = mysql.connector.connect(
        host=os.getenv("MYSQL_HOST", "localhost"),
        user=os.getenv("MYSQL_USER", "root"),
        password=os.getenv("MYSQL_PASSWORD", "password")
    )
    cursor = conn.cursor()
    
    # Read and execute the schema file
    schema_path = os.path.join(os.path.dirname(__file__), 'schema.sql')
    with open(schema_path, 'r') as f:
        schema_sql = f.read()
    
    for statement in schema_sql.split(';'):
        if statement.strip():
            cursor.execute(statement)
            
    conn.commit()
    cursor.close()
    conn.close()

def cosine_similarity(v1, v2):
    dot_product = np.dot(v1, v2)
    norm_v1 = np.linalg.norm(v1)
    norm_v2 = np.linalg.norm(v2)
    if norm_v1 == 0 or norm_v2 == 0:
        return 0.0
    return dot_product / (norm_v1 * norm_v2)

def get_relevant_rules(prompt_embedding, top_k=5):
    """
    Fetches rules from both permanent_rules and unfolded temp_rules,
    calculates cosine similarity in Python (since MySQL lacks pgvector),
    and returns the top_k most relevant rules.
    """
    conn = get_connection()
    cursor = conn.cursor(dictionary=True)
    
    all_rules = []
    
    # Fetch permanent rules
    cursor.execute("SELECT id, rule_text, embedding FROM permanent_rules")
    for row in cursor.fetchall():
        row['type'] = 'permanent'
        row['embedding'] = json.loads(row['embedding'])
        all_rules.append(row)
        
    # Fetch active, unfolded temp rules
    cursor.execute("""
        SELECT id, rule_text, embedding 
        FROM temp_rules 
        WHERE folded_into_weights = FALSE AND ttl > NOW()
    """)
    for row in cursor.fetchall():
        row['type'] = 'temp'
        row['embedding'] = json.loads(row['embedding'])
        all_rules.append(row)
        
    cursor.close()
    conn.close()
    
    # Calculate similarities
    prompt_vec = np.array(prompt_embedding)
    for rule in all_rules:
        rule_vec = np.array(rule['embedding'])
        rule['similarity'] = cosine_similarity(prompt_vec, rule_vec)
        
    # Sort by similarity descending
    all_rules.sort(key=lambda x: x['similarity'], reverse=True)
    
    return all_rules[:top_k]

def insert_training_log(thought, objection, proof, verdict):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO training_log (thought, objection, proof, verdict)
        VALUES (%s, %s, %s, %s)
    """, (thought, objection, proof, verdict))
    conn.commit()
    cursor.close()
    conn.close()

def insert_temp_rule(rule_text, embedding, ttl_days=7):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO temp_rules (rule_text, embedding, ttl)
        VALUES (%s, %s, DATE_ADD(NOW(), INTERVAL %s DAY))
    """, (rule_text, json.dumps(embedding), ttl_days))
    conn.commit()
    cursor.close()
    conn.close()
