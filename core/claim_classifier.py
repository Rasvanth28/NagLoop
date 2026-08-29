import ast
import re

# Routing is CODE-DRIVEN: a claim is only "checkable" if the proof actually
# contains parseable Python code. The [CHECKABLE]/[SUBJECTIVE] marker is parsed
# for logging only. See decisions.md D4.

FENCED_BLOCK_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
IMPORT_DEF_RE = re.compile(
    r"^(?:import\s+\S+|from\s+\S+\s+import\s+\S+|def\s+\w+\s*\(.*?\).*)\n.*",
    re.MULTILINE | re.DOTALL,
)


def is_parseable(code: str) -> bool:
    """True if the text parses as Python."""
    try:
        ast.parse(code)
        return True
    except SyntaxError:
        return False


def extract_code(proof: str):
    """Return the first parseable Python block from a proof, or None."""
    blocks = FENCED_BLOCK_RE.findall(proof)
    for block in blocks:
        code = block.strip()
        if is_parseable(code):
            return code

    m = IMPORT_DEF_RE.match(proof)
    if m:
        code = m.group(0).strip()
        if is_parseable(code):
            return code

    return None


def has_executable_statements(code: str) -> bool:
    """Heuristic: code has top-level statements beyond imports/definitions
    (i.e. it looks like a runnable script rather than a library module)."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    for node in tree.body:
        if not isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return True
    return False


def classify_claim(proof: str):
    """Classify a proof into (claim_type, code).

    Returns:
        claim_type: 'static' | 'execution' | 'subjective'
        code: the extracted code, or None if not checkable.
    """
    code = extract_code(proof)
    if code is None:
        return "subjective", None
    if has_executable_statements(code):
        return "execution", code
    return "static", code