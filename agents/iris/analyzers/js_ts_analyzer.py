"""Comment- and string-aware structural analyzer for JS/TS code."""
from __future__ import annotations

import re

_PII_LOG_RE = re.compile(
    r"\b(?:logger|console)\s*\.\s*(?:log|info|warn|error|debug)\s*\([^)]*"
    r"\b(?:password|passwd|secret|apiKey|api_key|cardNumber|card_number|pan|cvv|ssn|cpf|cnpj|authorization)\b",
    re.I | re.S,
)
_STATUS_PROP_RE = re.compile(r"\b(?:status|state)\s*:", re.I)
_ZERO_DEFAULT = r"\s*(?:\?\?|\|\|)\s*0(?:\.0+)?(?![\w.])"
# Bounded tokens allowed between a monetary identifier and its `?? 0` / `|| 0` fallback: sub-properties
# (`fee?.cents`), a non-null `!`, an `as <type>` cast, or closing parens (`Number(x.amount) || 0`).
# Kept to a few tokens so arbitrary expressions (the old 40-char span) cannot match again.
_MONEY_SUFFIX = r"(?:\??\.[A-Za-z_$][\w$]*|!|\s+as\s+[A-Za-z_$][\w$.]*(?:\[\])?|\s*\)){0,4}"
_MONEY_FALLBACK_RE = re.compile(
    r"\b(?:amount|price|fee|tax|balance|netAmount|grossAmount|totalAmount|"
    r"(?:order|invoice|checkout|cart|payment|charge)\??\.total)\b" + _MONEY_SUFFIX + _ZERO_DEFAULT, re.I,
)
_TOTAL_DEFAULT = re.compile(r"\btotal\b" + _ZERO_DEFAULT, re.I)


def _ambiguous_total(cleaned: str) -> bool:
    for line in cleaned.splitlines():
        if not _TOTAL_DEFAULT.search(line):
            continue
        if re.search(r"\bpages\[\d+\]\??\.total\b", line):
            continue
        obj = re.search(r"\b(\w+\.data)\??\.total\b", line)
        if obj and re.search(r"\b" + re.escape(obj[1]) + r"\??\.items\b", cleaned):
            continue
        return True
    return False


def strip_js_comments(source: str) -> str:
    """Remove // and /* */ comments while preserving string literals and newlines."""
    out: list[str] = []
    i, n = 0, len(source)
    quote: str | None = None
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and nxt == "/":
            while i < n and source[i] not in "\n\r\u2028\u2029":  # The four ECMAScript line terminators.
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (source[i] == "*" and source[i + 1] == "/"):
                if source[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _extract_balanced_call(text: str, open_paren_idx: int) -> str:
    depth = 0
    for j in range(open_paren_idx, len(text)):
        if text[j] == "(":
            depth += 1
        elif text[j] == ")":
            depth -= 1
            if depth == 0:
                return text[open_paren_idx : j + 1]
    return text[open_paren_idx : open_paren_idx + 400]


def analyze_js_ts_source(path: str, source: str) -> list[dict[str, object]]:
    """Run structural checks on JS/TS added snippets after stripping comments."""
    cleaned = strip_js_comments(source)
    findings: list[dict[str, object]] = []

    if re.search(r"\brejectUnauthorized\s*:\s*false\b", cleaned):
        findings.append({
            "severity": "blocker",
            "category": "security",
            "path": path,
            "message": "TLS verification disabled (`rejectUnauthorized: false`).",
        })

    if re.search(r"\$(?:execute|query)RawUnsafe\s*\(", cleaned):
        findings.append({
            "severity": "blocker",
            "category": "security",
            "path": path,
            "message": "Unsafe raw SQL call (`$queryRawUnsafe` / `$executeRawUnsafe`); use parameterized queries.",
        })

    for m in re.finditer(r"(?<!hash)(?<!hmac)(?<!cipher)\.update\s*\(", cleaned):
        args = _extract_balanced_call(cleaned, m.end() - 1)
        where_match = re.search(r"\bwhere\s*:\s*\{", args, re.I)
        if _STATUS_PROP_RE.search(args) and where_match:
            brace_start = where_match.end() - 1
            depth = 0
            brace_end = len(args)
            for idx in range(brace_start, len(args)):
                if args[idx] == "{":
                    depth += 1
                elif args[idx] == "}":
                    depth -= 1
                    if depth == 0:
                        brace_end = idx + 1
                        break
            where_block = args[brace_start:brace_end]
            if not _STATUS_PROP_RE.search(where_block):
                findings.append({
                    "severity": "blocker",
                    "category": "concurrency",
                    "path": path,
                    "message": "Status/state `.update()` does not guard the expected prior status inside `where` (TOCTOU race).",
                })

    if _MONEY_FALLBACK_RE.search(cleaned):
        findings.append({
            "severity": "blocker",
            "category": "integrity",
            "path": path,
            "message": "Silent `?? 0` / `|| 0` fallback on a monetary field can alter charged/settled amounts.",
        })
    elif _ambiguous_total(cleaned):
        findings.append({
            "severity": "fix",
            "category": "integrity",
            "path": path,
            "message": "Check whether a missing total can safely default to zero.",
        })

    if re.search(r"<svg\b[^>]*\bonKeyDown\b", cleaned, re.I):
        findings.append({
            "severity": "fix",
            "category": "input",
            "path": path,
            "message": "`onKeyDown` attached directly to `<svg>` stops firing whenever focus leaves the SVG element.",
        })

    if _PII_LOG_RE.search(cleaned):
        findings.append({
            "severity": "blocker",
            "category": "security",
            "path": path,
            "message": "Possible secret or PII field written to logs.",
        })

    return findings
