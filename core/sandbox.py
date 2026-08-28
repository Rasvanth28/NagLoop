import subprocess
import tempfile
import os

def run_in_mac_sandbox(python_code):
    """
    Executes Python code in a restricted macOS sandbox (seatbelt).
    Blocks network access and restricts file writes to a temporary directory.
    """
    sb_profile = """
    (version 1)
    (deny default)
    (allow file-read*)
    (allow process-exec)
    (deny network*)
    """
    
    with tempfile.TemporaryDirectory() as temp_dir:
        sb_profile += f'\n(allow file-write* (subpath "{temp_dir}"))'
        
        sb_file = os.path.join(temp_dir, "profile.sb")
        with open(sb_file, "w") as f:
            f.write(sb_profile)
            
        code_file = os.path.join(temp_dir, "test_code.py")
        with open(code_file, "w") as f:
            f.write(python_code)
            
        try:
            result = subprocess.run(
                ["sandbox-exec", "-f", sb_file, "python3", code_file],
                capture_output=True,
                text=True,
                timeout=5
            )
            return {
                "success": result.returncode == 0,
                "output": result.stdout,
                "error": result.stderr
            }
        except subprocess.TimeoutExpired:
            return {"success": False, "output": "", "error": "Execution timed out."}

def run_static_analysis(code):
    """
    Runs basic static analysis (Bandit) on a code snippet.
    Returns True if passed, False otherwise.
    """
    with tempfile.NamedTemporaryFile(suffix=".py", delete=False) as temp_file:
        temp_file.write(code.encode('utf-8'))
        temp_file_path = temp_file.name
        
    try:
        result = subprocess.run(
            ["bandit", "-r", temp_file_path, "-q"],
            capture_output=True,
            text=True
        )
        return result.returncode == 0, result.stdout
    finally:
        os.remove(temp_file_path)

def verify_checkable_claim(claim_type, payload):
    """
    Router for checkable claims. 
    Payload could be raw python code for execution or static analysis.
    """
    if claim_type == "static":
        return run_static_analysis(payload)
    elif claim_type == "execution":
        res = run_in_mac_sandbox(payload)
        return res['success'], res['error'] or res['output']
    return False, "Unknown claim type"
