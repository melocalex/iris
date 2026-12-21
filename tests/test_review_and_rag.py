"""Tests for structured review verdict derivation, diff anchoring, and BM25+graph RAG."""
from __future__ import annotations

from core import rag, review


def test_verdict_is_derived_in_code_and_unproven_cannot_block() -> None:
    res = review.validate_review_dict({
        "coverage": "complete",
        "coverage_notes": ["skipped vendor/"],  # Forces partial!
        "findings": [
            {"severity": "blocker", "category": "security", "claim": "No evidence", "evidence": ""},
        ],
    })
    assert res.coverage == "partial"
    assert res.findings[0].category == "unproven"
    assert res.findings[0].severity == "fix"
    assert res.verdict == "inconclusive"

    clean = review.validate_review_dict({"coverage": "complete", "findings": []})
    assert clean.verdict == "clean"

    partial_empty = review.validate_review_dict({"coverage": "partial", "findings": []})
    assert partial_empty.verdict == "inconclusive"


def test_inline_anchoring() -> None:
    diff = (
        "diff --git a/src/app.py b/src/app.py\n"
        "@@ -1,2 +1,3 @@\n"
        " def ok():\n"
        "+    x = 1\n"
        "     return 0\n"
    )
    lines = review.parse_commentable_lines(diff)
    assert 2 in lines["src/app.py"]
    res = review.validate_review_dict({
        "coverage": "complete",
        "findings": [
            {"severity": "fix", "category": "pattern", "path": "src/app.py", "line": 2, "evidence": "src/app.py:2", "claim": "Unused var"},
            {"severity": "fix", "category": "pattern", "path": "src/app.py", "line": 99, "evidence": "src/app.py:99", "claim": "Off hunk"},
        ],
    })
    inline, body_only = review.build_inline_comments(res.findings, lines)
    assert len(inline) == 1
    assert len(body_only) == 1
    md = review.render_github_review(res, body_findings=body_only)
    assert "Off hunk" in md


def test_hybrid_rag_bm25_and_graph_honest_mode() -> None:
    store = rag.HybridRAG(":memory:")
    assert store.mode == "bm25+graph"  # No fake hash vectors!
    store.upsert(repo="api", path="src/pay.py", title="Payment Handler", body="idempotency key charge refund", trust="team")
    store.upsert(repo="api", path="pr/ext.md", title="External PR", body="idempotency refund", trust="external")
    store.add_edge("web", "src/checkout.ts", "api", "/v1/charge", "http_consumes")

    hits = store.search("idempotency", trust_only="team")
    assert len(hits) == 1
    assert hits[0]["path"] == "src/pay.py"
    assert store.consumers_of("api", "/v1/charge")[0]["repo"] == "web"
    store.close()
