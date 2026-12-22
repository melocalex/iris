"""Real Python AST analyzer for Stage 0 preflight checks (zero LLM cost).

Handles partial/indented diff hunks cleanly: tries direct `ast.parse`, then `textwrap.dedent`,
then wrapping in `if True:` for mixed-indent fragments. If parsing still fails, masks comments,
string literals, and multiline docstrings before running fallback regexes (never fails open with `[]`).
"""
from __future__ import annotations

import ast
import io
import re
import textwrap
import tokenize

# Everything `ast.parse` raises on hostile source. Deep nesting raises RecursionError or MemoryError.
PARSE_ERRORS = (SyntaxError, ValueError, RecursionError, MemoryError)

_PII_NAME_RE = re.compile(
    r"\b(?:password|passwd|secret|api_key|token|pan|card_number|cvv|ssn|cpf|cnpj|pin_block|authorization)\b",
    re.I,
)
_HTTP_FUNCS = frozenset({"get", "post", "put", "patch", "delete", "request", "urlopen"})

# Fail-closed fallback regexes used only when even dedent/wrap cannot parse the diff fragment.
_FALLBACK_VERIFY_FALSE_RE = re.compile(r"\bverify\s*=\s*False\b")
_FALLBACK_SHELL_TRUE_RE = re.compile(r"\bshell\s*=\s*True\b")
_FALLBACK_EVAL_EXEC_RE = re.compile(r"(?<!\.)\b(?:eval|exec)\s*\(")
_FALLBACK_WHILE_TRUE_RE = re.compile(r"^\s*while\s+True\s*:")
_FALLBACK_LOOP_EXIT_RE = re.compile(r"\b(?:break|return|raise|sleep)\b")
# Matches the call only. One pattern for the call and the identifier takes quadratic time on a long line.
_FALLBACK_LOG_CALL_RE = re.compile(
    r"\b(?:logger|logging|log|print)\s*(?:\.\s*(?:info|warn|warning|error|debug|exception|critical)\s*)?\(",
    re.I,
)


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


def _mask_strings_and_comments_stateful(source: str) -> list[str]:
    """Stateful fallback masker when `tokenize` hits an unterminated string/triple-quote."""
    lines: list[str] = []
    triple: str | None = None
    for raw in source.split("\n"):
        out: list[str] = []
        i, n = 0, len(raw)
        quote: str | None = None
        while i < n:
            ch = raw[i]
            if triple is not None:
                if raw.startswith(triple, i):
                    i += 3
                    triple = None
                else:
                    i += 1
                continue
            if quote is not None:
                if ch == "\\" and i + 1 < n:
                    i += 2
                    continue
                if ch == quote:
                    quote = None
                i += 1
                continue
            if raw.startswith(('"""', "'''"), i):
                triple = raw[i : i + 3]
                out.append('""')
                i += 3
                continue
            if ch in ("'", '"'):
                quote = ch
                out.append('""')
                i += 1
                continue
            if ch == "#":
                break
            out.append(ch)
            i += 1
        lines.append("".join(out))
    return lines


def _code_only_lines(source: str) -> list[str]:
    """Return per-line source with comments, strings, and multiline docstrings blanked out.

    `splitlines()` also splits at form feeds and Unicode separators. Python does not, so the line numbers would move.
    """
    lines = source.split("\n")
    masked = [list(ln) for ln in lines]
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type not in (tokenize.COMMENT, tokenize.STRING):
                continue
            srow, scol = tok.start
            erow, ecol = tok.end
            for r in range(srow - 1, min(erow, len(masked))):
                c_start = scol if r == srow - 1 else 0
                c_end = ecol if r == erow - 1 else len(masked[r])
                for c in range(c_start, min(c_end, len(masked[r]))):
                    masked[r][c] = " "
        return ["".join(row) for row in masked]
    except Exception:  # The error type depends on the Python version: a NUL byte raises SystemError on 3.12.
        return _mask_strings_and_comments_stateful(source)


def _parse_python_snippet(path: str, source: str) -> tuple[ast.Module, str, int] | None:
    """Return `(tree, parsed_source, line_offset)` for full files or indented diff hunks.

    New indentation can only fix a `SyntaxError`. Any other parse error stops the attempts.
    """
    try:
        return ast.parse(source, filename=path), source, 0
    except SyntaxError:
        pass
    except PARSE_ERRORS:
        return None

    dedented = textwrap.dedent(source)
    try:
        return ast.parse(dedented, filename=path), dedented, 0
    except SyntaxError:
        pass
    except PARSE_ERRORS:
        return None

    wrapped = "if True:\n" + textwrap.indent(dedented, "    ")
    try:
        return ast.parse(wrapped, filename=path), wrapped, 1
    except SyntaxError:
        pass
    except PARSE_ERRORS:
        return None

    # Mixed-indentation hunks concatenated together: normalize each non-empty line to 4 spaces inside `if True:`.
    normalized = "if True:\n" + "\n".join(
        f"    {ln.lstrip()}" if ln.strip() else ""
        for ln in source.split("\n")
    )
    try:
        return ast.parse(normalized, filename=path), normalized, 1
    except PARSE_ERRORS:
        return None


def _fallback_regex_scan(path: str, source: str) -> list[dict[str, object]]:
    """Fail-closed scan on unparseable fragments (ignores comments, strings, and docstrings)."""
    code_lines = _code_only_lines(source)
    code_blob = "\n".join(code_lines)
    has_loop_exit = bool(_FALLBACK_LOOP_EXIT_RE.search(code_blob))
    findings: list[dict[str, object]] = [
        {
            "severity": "suggestion",
            "category": "pattern",
            "path": path,
            "coverage_gap": True,
            "message": "Partial Python fragment could not be parsed by AST; security checks fell back to line scanning.",
        }
    ]
    # Report every match: `incremental.py` drops the lines that the PR did not change.
    for lineno, code in enumerate(code_lines, start=1):
        if not code.strip():
            continue
        if _FALLBACK_VERIFY_FALSE_RE.search(code):
            findings.append({
                "severity": "blocker",
                "category": "security",
                "path": path,
                "line": lineno,
                "end_line": lineno,
                "message": "TLS certificate verification disabled (`verify=False`).",
            })
        if _FALLBACK_SHELL_TRUE_RE.search(code):
            findings.append({
                "severity": "fix",
                "category": "security",
                "path": path,
                "line": lineno,
                "end_line": lineno,
                "message": "`shell=True` increases command-injection surface; pass an argument list instead.",
            })
        if _FALLBACK_EVAL_EXEC_RE.search(code):
            findings.append({
                "severity": "blocker",
                "category": "security",
                "path": path,
                "line": lineno,
                "end_line": lineno,
                "message": "Dynamic code execution via `eval()`/`exec()`.",
            })
        if _FALLBACK_WHILE_TRUE_RE.search(code) and not has_loop_exit:
            findings.append({
                "severity": "fix",
                "category": "scale",
                "path": path,
                "line": lineno,
                "end_line": lineno,
                "message": "Possible unbounded `while True:` loop (AST parse fell back to line scan; verify exit/backoff).",
            })
        log_call = _FALLBACK_LOG_CALL_RE.search(code)
        if log_call and _PII_NAME_RE.search(code, log_call.end()):
            findings.append({
                "severity": "blocker",
                "category": "security",
                "path": path,
                "line": lineno,
                "end_line": lineno,
                "message": "Possible secret/PII identifier logged.",
            })
    return findings


_SCOPES = (
    ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef,
    ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
)


def _local_uses(tree: ast.Module) -> set[int]:
    """The `id()` of each name that its scope, or a scope around it, assigns or takes as a parameter.

    An import in the same scope wins. A name in one function says nothing about the next function.
    """
    found: set[int] = set()
    scopes: list[tuple[ast.AST, frozenset[str]]] = [(tree, frozenset())]
    while scopes:
        scope, names = scopes.pop()
        own, inner, stack = [], [], list(ast.iter_child_nodes(scope))
        while stack:
            node = stack.pop()
            own.append(node)
            if isinstance(node, _SCOPES):
                inner.append(node)
            else:
                stack.extend(ast.iter_child_nodes(node))
        if not isinstance(scope, ast.ClassDef):  # the methods of a class do not see its names
            names |= {n.id for n in own if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
            names |= {n.arg for n in own if isinstance(n, ast.arg)}
        imports = [a for n in own if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names]
        names -= {(a.asname or a.name).split(".")[0] for a in imports}
        found |= {id(n) for n in own if isinstance(n, ast.Name) and n.id in names}
        scopes.extend((node, names) for node in inner)
    return found


def analyze_python_source(path: str, source: str, *, tree: ast.Module | None = None) -> list[dict[str, object]]:
    """Parse Python with stdlib `ast` (with hunk dedent/wrap + string-aware regex fallback)."""
    if tree is not None:
        parsed_src, line_offset = source, 0
    else:
        if not (source or "").strip():
            return []
        parsed = _parse_python_snippet(path, source)
        if parsed is None:
            return _fallback_regex_scan(path, source)
        tree, parsed_src, line_offset = parsed

    findings: list[dict[str, object]] = []
    local_uses = _local_uses(tree)
    for node in ast.walk(tree):
        lineno = max(1, getattr(node, "lineno", 1) - line_offset)
        raw_end = getattr(node, "end_lineno", None)
        end_lineno = max(lineno, raw_end - line_offset) if isinstance(raw_end, int) else None
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
            kw_map = {kw.arg: kw.value for kw in node.keywords if kw.arg}

            if "verify" in kw_map and isinstance(kw_map["verify"], ast.Constant) and kw_map["verify"].value is False:
                findings.append({
                    "severity": "blocker",
                    "category": "security",
                    "path": path,
                    "line": lineno,
                    "end_line": end_lineno,
                    "message": "TLS certificate verification disabled (`verify=False`).",
                })

            if "shell" in kw_map and isinstance(kw_map["shell"], ast.Constant) and kw_map["shell"].value is True:
                findings.append({
                    "severity": "fix",
                    "category": "security",
                    "path": path,
                    "line": lineno,
                    "end_line": end_lineno,
                    "message": "`shell=True` increases command-injection surface; pass an argument list instead.",
                })

            if isinstance(fn, ast.Name) and fn.id in ("eval", "exec"):
                findings.append({
                    "severity": "blocker",
                    "category": "security",
                    "path": path,
                    "line": lineno,
                    "end_line": end_lineno,
                    "message": f"Dynamic code execution via `{fn.id}()`.",
                })

            if isinstance(fn, ast.Attribute) and fn.attr in _HTTP_FUNCS:
                owner = fn.value.id if isinstance(fn.value, ast.Name) else ""
                if (
                    owner in ("requests", "httpx", "urllib", "request")
                    and id(fn.value) not in local_uses
                    and "timeout" not in kw_map
                ):
                    findings.append({
                        "severity": "fix",
                        "category": "scale",
                        "path": path,
                        "line": lineno,
                        "end_line": end_lineno,
                        "message": f"`{owner}.{fn.attr}()` called without an explicit timeout.",
                    })

            if name in ("info", "warn", "warning", "error", "debug", "exception", "critical", "print"):
                for arg in node.args:
                    segment = ast.get_source_segment(parsed_src, arg) or ""
                    if _PII_NAME_RE.search(segment):
                        findings.append({
                            "severity": "blocker",
                            "category": "security",
                            "path": path,
                            "line": lineno,
                            "end_line": end_lineno,
                            "message": f"Possible secret/PII identifier logged in `{name}()`: `{segment[:60]}`.",
                        })
                        break

        elif isinstance(node, ast.ExceptHandler) and node.type is None:
            findings.append({
                "severity": "suggestion",
                "category": "pattern",
                "path": path,
                "line": lineno,
                "end_line": end_lineno,
                "message": "Bare `except:` swallows KeyboardInterrupt and SystemExit; catch specific exceptions.",
            })

        elif isinstance(node, ast.While):
            if isinstance(node.test, ast.Constant) and node.test.value is True and not _has_sleep_break_or_return(node):
                findings.append({
                    "severity": "blocker",
                    "category": "scale",
                    "path": path,
                    "line": lineno,
                    "end_line": end_lineno,
                    "message": "Unbounded `while True:` loop with no break, return, raise, or sleep/backoff.",
                })

    return findings
