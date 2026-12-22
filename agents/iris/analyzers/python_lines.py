"""Read a piece of Python line by line, for code that a parser cannot read."""
from __future__ import annotations

import ast
import io
import keyword
import re
import tokenize

# Everything `ast.parse` raises on hostile source. Deep nesting raises RecursionError or MemoryError.
PARSE_ERRORS = (SyntaxError, ValueError, RecursionError, MemoryError)

PII_NAME_RE = re.compile(
    r"\b(?:password|passwd|secret|api_key|token|pan|card_number|cvv|ssn|cpf|cnpj|pin_block|authorization)\b",
    re.I,
)
# Fail-closed fallback regexes used only when even dedent/wrap cannot parse the diff fragment.
_FALLBACK_VERIFY_FALSE_RE = re.compile(r"\bverify\s*=\s*False\b")
_FALLBACK_SHELL_TRUE_RE = re.compile(r"\bshell\s*=\s*True\b")
_FALLBACK_EVAL_EXEC_RE = re.compile(r"(?<!\.)\b(?:eval|exec)\s*\(")
_FALLBACK_WHILE_TRUE_RE = re.compile(r"^\s*while\s+True\s*:")
_FALLBACK_LOOP_EXIT_RE = re.compile(r"\b(?:break|return|raise|sleep)\b")
_F_PREFIX_RE = re.compile(r"(?<!\w)(?:f|fr|rf)$", re.I)
_TWO_WORDS_RE = re.compile(r"(?<![\w.])([^\W\d]\w*)[ \t]+(?=([^\W\d]\w*))")
# Triple quotes after one of these start a string. After other text, they can also end one.
_STRING_START_RE = re.compile(r"(?:[=(\[{,:+%]|\breturn)\s*[a-z]{0,2}$", re.I)
# Matches the call only. One pattern for the call and the identifier takes quadratic time on a long line.
_FALLBACK_LOG_CALL_RE = re.compile(
    r"\b(?:logger|logging|log|print)\s*(?:\.\s*(?:info|warn|warning|error|debug|exception|critical)\s*)?\(",
    re.I,
)


def _mask_strings_and_comments_stateful(source: str, triple: str | None = None) -> list[str]:
    """Stateful fallback masker when `tokenize` hits an unterminated string/triple-quote.

    `triple` holds the quotes of the string that the source starts in. An f-string stays visible: it holds code.
    """
    lines: list[str] = []
    visible = False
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
                    out.append(ch if visible else "")
                    i += 1
                continue
            if quote is not None:
                if ch == "\\" and i + 1 < n:
                    i += 2
                    continue
                if ch == quote:
                    quote = None
                elif visible:
                    out.append(ch)
                i += 1
                continue
            if ch in ("'", '"'):
                visible = bool(_F_PREFIX_RE.search(raw[max(0, i - 3) : i]))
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


def code_only_lines(source: str) -> list[str]:
    """Return per-line source with comments, strings, and multiline docstrings blanked out.

    `splitlines()` also splits at form feeds and Unicode separators. Python does not, so the line numbers would move.
    """
    lines = source.split("\n")
    masked = [list(ln) for ln in lines]
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type not in (tokenize.COMMENT, tokenize.STRING):
                continue
            # Python 3.11 gives an f-string as one string. Later versions give its parts, and they stay visible.
            if tok.type == tokenize.STRING and "f" in tok.string[: tok.string.index(tok.string[-1])].lower():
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


def _is_text(code: str) -> bool:
    """True when a line cannot be Python: it holds two names in a row. An f-string can hold such text and code."""
    return not re.search(r"[\"'{}]", code) and any(
        not (keyword.iskeyword(a) or keyword.iskeyword(b) or keyword.issoftkeyword(a))
        for a, b in _TWO_WORDS_RE.findall(code)
    )


def _is_code(line: str) -> bool:
    """True when one line, or one part of a call, is Python that does something. Prose and single words are not."""
    line = line.strip(" \t;")
    for start, end in (("", ""), ("", " pass"), ("", ")"), ("f(", ""), ("f(", ")")):
        try:
            tree = ast.parse(start + line + end)
        except PARSE_ERRORS:
            continue
        calls = sum(isinstance(node, (ast.Call, ast.keyword)) for node in ast.walk(tree)) - bool(start)
        return calls > 0 or not all(isinstance(node, (ast.Expr, ast.AnnAssign)) for node in tree.body)
    return False


def hidden_code(piece: str) -> list[tuple[list[str], dict[int, bool]]]:
    """Read a piece as if it starts inside a string, once for each kind of triple quotes in it.

    A piece can hold the end of a docstring. Its first quotes close a string, and a parser reads them as the start
    of one, so the code after them looks like text. Each reading gives the lines, and the numbers of the lines that
    change. The value is true when such a line is surely code. It is false when the text around the quotes looks like
    the start of a string. The author of the PR writes that text, so the caller must not ignore a match there.
    """
    readings = []
    seen = _mask_strings_and_comments_stateful(piece)
    for quotes in ('"""', "'''"):
        before, found, after = piece.partition(quotes)
        if found:
            starts = _STRING_START_RE.search(before) or after[:1].isalnum()
            lines = _mask_strings_and_comments_stateful(piece, quotes)
            rows = enumerate(zip(piece.split("\n"), seen, lines), start=1)
            readings.append((lines, {
                n: not starts and (_is_code(raw) or _is_code(code))
                for n, (raw, old, code) in rows
                if code.strip() and code != old
            }))
    return readings


def _endless_loop(code_lines: list[str], index: int) -> tuple[str, str] | None:
    """Severity and message for the `while True:` at `index`. Only its own body can end it, not the code around it."""
    indent = len(code_lines[index]) - len(code_lines[index].lstrip())
    body, whole = [code_lines[index].partition(":")[2]], False
    for code in filter(str.strip, code_lines[index + 1 :]):
        text = code.lstrip()
        if len(code) - len(text) <= indent and text[0] not in ")]}":
            sofar = "\n".join(body)
            whole = sum(map(sofar.count, "([{")) <= sum(map(sofar.count, ")]}"))  # an open bracket: not sure
            break
        body.append(code)
    if _FALLBACK_LOOP_EXIT_RE.search("\n".join(body)):
        return None
    if whole:
        return "blocker", "Unbounded `while True:` loop with no break, return, raise, or sleep/backoff."
    return "fix", "Possible unbounded `while True:` loop (AST parse fell back to line scan; verify exit/backoff)."


def scan_lines(path: str, code_lines: list[str]) -> list[dict[str, object]]:
    """Look for dangerous code line by line, without a parser."""
    findings: list[dict[str, object]] = []
    # Report every match: `incremental.py` drops the lines that the PR did not change.
    for lineno, code in enumerate(code_lines, start=1):
        if not code.strip() or _is_text(code):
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
        if _FALLBACK_WHILE_TRUE_RE.search(code) and (loop := _endless_loop(code_lines, lineno - 1)):
            findings.append({
                "severity": loop[0],
                "category": "scale",
                "path": path,
                "line": lineno,
                "end_line": lineno,
                "message": loop[1],
            })
        log_call = _FALLBACK_LOG_CALL_RE.search(code)
        if log_call and PII_NAME_RE.search(code, log_call.end()):
            findings.append({
                "severity": "blocker",
                "category": "security",
                "path": path,
                "line": lineno,
                "end_line": lineno,
                "message": "Possible secret/PII identifier logged.",
            })
    return findings
