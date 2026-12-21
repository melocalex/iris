"""Conservative review reminders for Kotlin and Java payment code."""

import re

_TOKENS = re.compile(r'//[^\n]*|/\*.*?\*/|""".*?"""|"(?:\\.|[^"\\])*"', re.S)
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


def analyze_jvm(path, source):
    cleaned = _TOKENS.sub(lambda m: "\n" * m[0].count("\n") + " ", source)
    for pattern, category, message in _RULES:
        if re.search(pattern, cleaned, re.I):
            yield dict(path=path, severity="fix", category=category, message=message)
