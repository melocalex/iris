"""Real Python AST analyzer for Stage 0 preflight checks (zero LLM cost)."""
from __future__ import annotations

import ast
import re

_PII_NAME_RE = re.compile(
    r"\b(?:password|passwd|secret|api_key|token|pan|card_number|cvv|ssn|cpf|cnpj|pin_block|authorization)\b",
    re.I,
)
_HTTP_FUNCS = frozenset({"get", "post", "put", "patch", "delete", "request", "urlopen"})


def _has_sleep_break_or_return(loop: ast.While) -> bool:
    for node in ast.walk(loop):
        if isinstance(node, (ast.Break, ast.Return, ast.Raise)):
            return True
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
            if name == "sleep":
                return True
    return False


def analyze_python_source(path: str, source: str, *, tree: ast.Module | None = None) -> list[dict[str, object]]:
    """Parse Python with stdlib `ast` and emit objective security/reliability findings."""
    try:
        tree = tree or ast.parse(source, filename=path)
    except SyntaxError:
        return []

    findings: list[dict[str, object]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
            kw_map = {kw.arg: kw.value for kw in node.keywords if kw.arg}

            # TLS verification disabled
            if "verify" in kw_map and isinstance(kw_map["verify"], ast.Constant) and kw_map["verify"].value is False:
                findings.append({
                    "severity": "blocker",
                    "category": "security",
                    "path": path,
                    "line": node.lineno,
                    "end_line": node.end_lineno,
                    "message": "TLS certificate verification disabled (`verify=False`).",
                })

            # subprocess shell=True
            if "shell" in kw_map and isinstance(kw_map["shell"], ast.Constant) and kw_map["shell"].value is True:
                findings.append({
                    "severity": "fix",
                    "category": "security",
                    "path": path,
                    "line": node.lineno,
                    "end_line": node.end_lineno,
                    "message": "`shell=True` increases command-injection surface; pass an argument list instead.",
                })

            # Dangerous dynamic execution
            if isinstance(fn, ast.Name) and fn.id in ("eval", "exec"):
                findings.append({
                    "severity": "blocker",
                    "category": "security",
                    "path": path,
                    "line": node.lineno,
                    "end_line": node.end_lineno,
                    "message": f"Dynamic code execution via `{fn.id}()`.",
                })

            # HTTP call without timeout
            if isinstance(fn, ast.Attribute) and fn.attr in _HTTP_FUNCS:
                owner = fn.value.id if isinstance(fn.value, ast.Name) else ""
                if owner in ("requests", "httpx", "urllib", "request") and "timeout" not in kw_map:
                    findings.append({
                        "severity": "fix",
                        "category": "scale",
                        "path": path,
                        "line": node.lineno,
                        "end_line": node.end_lineno,
                        "message": f"`{owner}.{fn.attr}()` called without an explicit timeout.",
                    })

            # PII / secret variable names passed to logger/print
            if name in ("info", "warn", "warning", "error", "debug", "exception", "critical", "print"):
                for arg in node.args:
                    segment = ast.get_source_segment(source, arg) or ""
                    if _PII_NAME_RE.search(segment):
                        findings.append({
                            "severity": "blocker",
                            "category": "security",
                            "path": path,
                            "line": node.lineno,
                            "end_line": node.end_lineno,
                            "message": f"Possible secret/PII identifier logged in `{name}()`: `{segment[:60]}`.",
                        })
                        break

        elif isinstance(node, ast.ExceptHandler) and node.type is None:
            findings.append({
                "severity": "suggestion",
                "category": "pattern",
                "path": path,
                "line": node.lineno,
                "end_line": node.end_lineno,
                "message": "Bare `except:` swallows KeyboardInterrupt and SystemExit; catch specific exceptions.",
            })

        elif isinstance(node, ast.While):
            if isinstance(node.test, ast.Constant) and node.test.value is True and not _has_sleep_break_or_return(node):
                findings.append({
                    "severity": "blocker",
                    "category": "scale",
                    "path": path,
                    "line": node.lineno,
                    "end_line": node.end_lineno,
                    "message": "Unbounded `while True:` loop with no break, return, raise, or sleep/backoff.",
                })

    return findings
