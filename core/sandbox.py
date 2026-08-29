import os
import resource
import shutil
import subprocess
import sys
import tempfile

# Sandbox execution: subprocess + macOS seatbelt, with real CPU/memory caps
# applied inside the child (decisions.md D5). Reads are scoped to the temp dir
# and the Python runtime only; network is fully denied.

SANDBOX_TIMEOUT = float(os.getenv("SANDBOX_TIMEOUT", "5"))
SANDBOX_MEM_LIMIT_MB = int(os.getenv("SANDBOX_MEM_LIMIT_MB", "2048"))
SANDBOX_CPU_SECS = float(os.getenv("SANDBOX_CPU_SECS", "2"))


def _apply_limits():
    """Applied in the forked child (preexec_fn) before exec.

    RLIMIT_CPU is enforced on macOS. RLIMIT_AS is NOT supported on macOS
    (setrlimit returns EINVAL, and the OS does not enforce address-space
    limits), so it is applied best-effort; the seatbelt + CPU cap + timeout
    are the real protection.
    """
    resource.setrlimit(resource.RLIMIT_CPU, (int(SANDBOX_CPU_SECS), int(SANDBOX_CPU_SECS)))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    mem_bytes = SANDBOX_MEM_LIMIT_MB * 1024 * 1024
    for rlimit in (resource.RLIMIT_AS, resource.RLIMIT_DATA):
        try:
            resource.setrlimit(rlimit, (mem_bytes, mem_bytes))
        except ValueError:
            pass  # not supported on macOS; guarded by seatbelt + timeout


def _seatbelt_profile(temp_dir, home_dir="/Users"):
    """Locked-down seatbelt profile for the sandboxed interpreter.

    Strategy (decisions D5): the sandboxed code runs on the BASE interpreter in
    isolated mode (`-I`), so it never needs to read anything under /Users (no
    pyvenv.cfg, no venv/user site-packages). Reads are therefore allowed broadly
    but with an explicit DENY on user home dirs — where ~/.ssh, ~/.aws, ~/.env
    and project files live. Writes stay scoped to the temp dir; network is fully
    denied. (A subpath allowlist proved fragile on this stack: anaconda py 3.13
    aborts under one, and seatbelt `deny` rules take precedence over any
    `allow` carve-out.)
    """
    sb = "(version 1)\n(deny default)\n"
    sb += "(allow process-exec)\n(allow process-fork)\n"
    sb += "(allow signal (target self))\n"
    sb += "(allow sysctl-read)\n"
    sb += "(allow mach-lookup)\n"
    sb += "(allow file-read-metadata)\n"
    sb += f'(deny file-read* (subpath "{home_dir}"))\n'
    sb += "(allow file-read*)\n"
    sb += f'(allow file-write* (subpath "{temp_dir}"))\n'
    sb += "(deny network*)\n"
    return sb


def run_in_mac_sandbox(python_code):
    """Execute Python code in a restricted macOS sandbox.

    Blocks network access, denies reads of user home dirs (secrets), scopes
    writes to a temp dir, and caps CPU/memory inside the child process. Runs on
    the base interpreter in isolated mode (-I) so no /Users reads are required.
    """
    base_interpreter = getattr(sys, "_base_executable", sys.executable)

    with tempfile.TemporaryDirectory() as temp_dir:
        sb_profile = _seatbelt_profile(temp_dir)

        sb_file = os.path.join(temp_dir, "profile.sb")
        with open(sb_file, "w") as f:
            f.write(sb_profile)

        code_file = os.path.join(temp_dir, "test_code.py")
        with open(code_file, "w") as f:
            f.write(python_code)

        try:
            result = subprocess.run(
                ["sandbox-exec", "-f", sb_file, base_interpreter, "-I", code_file],
                capture_output=True,
                text=True,
                timeout=SANDBOX_TIMEOUT,
                preexec_fn=_apply_limits,
            )
            return {
                "success": result.returncode == 0,
                "output": result.stdout,
                "error": result.stderr,
            }
        except subprocess.TimeoutExpired:
            return {"success": False, "output": "", "error": f"Execution timed out ({SANDBOX_TIMEOUT}s)."}
        except OSError as exc:
            return {"success": False, "output": "", "error": f"Sandbox error: {exc}"}


def _find_tool(name):
    """Locate a CLI tool, preferring the active venv's bin over PATH."""
    venv_bin = os.path.join(os.path.dirname(sys.executable), name)
    if os.path.isfile(venv_bin) and os.access(venv_bin, os.X_OK):
        return venv_bin
    return shutil.which(name)


def run_static_analysis(code):
    """Run Bandit on a code snippet.

    Bandit 1.9.x exit codes: 0 = no issues at the default severity/confidence
    threshold, 1 = issues found (fail), 2 = internal error (treat as fail).
    """
    with tempfile.NamedTemporaryFile(suffix=".py", delete=False, mode="w") as temp_file:
        temp_file.write(code)
        temp_file_path = temp_file.name

    try:
        bandit = _find_tool("bandit")
        if bandit is None:
            return False, "bandit not installed."
        result = subprocess.run(
            [bandit, "-q", "-r", temp_file_path],
            capture_output=True,
            text=True,
            timeout=SANDBOX_TIMEOUT,
        )
        return result.returncode == 0, result.stdout or result.stderr
    except subprocess.TimeoutExpired:
        return False, "Static analysis timed out."
    finally:
        os.remove(temp_file_path)


def run_semgrep(code, config="p/security-audit"):
    """Best-effort Semgrep scan (used by the eval harness for security verdicts)."""
    with tempfile.NamedTemporaryFile(suffix=".py", delete=False, mode="w") as temp_file:
        temp_file.write(code)
        temp_file_path = temp_file.name

    try:
        semgrep = _find_tool("semgrep")
        if semgrep is None:
            return False, "semgrep not installed."
        result = subprocess.run(
            [semgrep, "--config", config, "--quiet", temp_file_path],
            capture_output=True,
            text=True,
            timeout=SANDBOX_TIMEOUT,
        )
        return result.returncode == 0, result.stdout or result.stderr
    except subprocess.TimeoutExpired:
        return False, "Semgrep timed out."
    finally:
        os.remove(temp_file_path)


def verify_checkable_claim(claim_type, code):
    """Router for checkable claims. `code` must be extracted Python, never prose.

    claim_type: 'static' (bandit) or 'execution' (sandboxed run).
    """
    if claim_type == "static":
        return run_static_analysis(code)
    elif claim_type == "execution":
        res = run_in_mac_sandbox(code)
        return res["success"], res["error"] or res["output"]
    return False, "Unknown claim type"