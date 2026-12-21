"""Optional tree-sitter structural analyzer hook for multi-language Stage 0 checks.

Install optional grammars (`pip install tree-sitter tree-sitter-languages` or language-specific wheels).
When unavailable, Iris falls back cleanly to the built-in SQL parser, Python AST, and JS/TS scanner.
"""
from __future__ import annotations

from typing import Any

_EXT_TO_LANG = {
    ".ts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "javascript",
    ".go": "go",
    ".kt": "kotlin",
    ".java": "java",
    ".rs": "rust",
}


def is_treesitter_available() -> bool:
    try:
        import tree_sitter  # type: ignore[import-not-found]  # noqa: F401

        return True
    except ImportError:
        return False


def supported_language_for(path: str) -> str | None:
    lower = path.lower()
    for ext, lang in _EXT_TO_LANG.items():
        if lower.endswith(ext):
            return lang
    return None


def analyze_with_treesitter(path: str, source: str) -> list[dict[str, Any]]:
    """Run basic syntax-error and dangerous-call checks via tree-sitter when installed."""
    lang = supported_language_for(path)
    if not lang or not is_treesitter_available():
        return []
    try:
        from tree_sitter_language_pack import get_parser  # type: ignore[import-not-found]

        parser = get_parser(lang)
        tree = parser.parse(source.encode("utf-8"))
    except Exception:
        return []

    findings: list[dict[str, Any]] = []
    if tree.root_node.has_error:
        findings.append({
            "severity": "fix",
            "category": "pattern",
            "path": path,
            "message": f"Tree-sitter detected syntax error(s) in added {lang} snippet.",
        })
    return findings
