"""Conservative review reminders for Kotlin and Java payment code."""

import re

# The character literal '"' is a token of its own. Its quote does not start a string.
_TOKENS = re.compile(r'//[^\n]*|/\*.*?\*/|""".*?"""|"(?:\\.|[^"\\])*"|' + r"'\\?\"'", re.S)
_UNICODE_ESCAPE = re.compile(r"\\(?:\\|u+([0-9a-fA-F]{4}))")
_RULES = (
    (
        r"\b(?:BigDecimal|BigDecimal\.valueOf)\s*\(\s*(?:amount|price|total|balance)\s*\.\s*(?:toDouble|doubleValue)\s*\(",
        "integrity",
        "Money passes through floating point before BigDecimal conversion. Preserve decimal precision.",
    ),
    (
        r"\b(?:amount|price|total|balance)\s*(?:\?\:|\?\?)\s*0\b",
        "integrity",
        "Confirm that a missing monetary amount may default to zero.",
    ),
    (
        r"\b(?:Log|logger|log|Timber)\s*\.\s*(?:d|i|e|w|info|warn|debug|error)\s*\([^;\n]*\b(?:cvv|pan|cardNumber|pinBlock)\b",
        "security",
        "Check that payment identifiers are masked before logging.",
    ),
    (
        r"\b(?:charge|refund|capture|settle|reverse)\s*\([^;\n]*\)\s*\.\s*retry\s*\(",
        "concurrency",
        "Verify a stable idempotency key across payment retries.",
    ),
)


def decode_unicode_escapes(source: str) -> str:
    r"""Translate the ASCII `\uXXXX` escapes of Java source, as the compiler does before it reads comments.

    A backslash after an odd number of backslashes starts no escape. NUL and non-ASCII escapes stay as text:
    a NUL stops the semantic parser, and half of a surrogate pair cannot be encoded.
    """

    def char(match: re.Match[str]) -> str:
        code = int(match[1] or "0", 16)
        return chr(code) if 0 < code < 128 else match[0]

    return _UNICODE_ESCAPE.sub(char, source)


def analyze_jvm(path, source):
    cleaned = _TOKENS.sub(lambda m: "\n" * m[0].count("\n") + " ", source)
    for pattern, category, message in _RULES:
        if re.search(pattern, cleaned, re.I):
            yield dict(path=path, severity="fix", category=category, message=message)
