"""MCP stdio server exposing Iris's deterministic Python harness to OpenBot and any MCP host.

Allows OpenBot to drive the LLM/conversation while Iris's Python harness still enforces
Stage 0 structural preflight, Shield nonce-fencing, structured review validation, hybrid RAG,
report aggregation, and sandboxed auditing.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from agents.iris.preflight import analyze_pr
from core import db, onboarding, review, shield


def handle_tool_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Dispatch a single MCP tool call (pure function for easy offline testing)."""
    if name == "preflight_pr":
        return analyze_pr(
            str(arguments.get("diff") or ""),
            files=list(arguments.get("files") or []),
            body=str(arguments.get("body") or ""),
            checks=list(arguments.get("checks") or []),
        )
    if name == "validate_review":
        res = review.validate_review_dict(
            dict(arguments.get("review") or {}),
            touched_files=set(arguments.get("touched_files") or []) or None,
        )
        return {
            "verdict": res.verdict,
            "coverage": res.coverage,
            "markdown": review.render_github_review(res),
        }
    if name == "fence_untrusted":
        nonce = shield.new_nonce()
        prov = shield.Provenance(
            source_type=str(arguments.get("source_type") or "external"),
            external=True,
            author=str(arguments.get("author") or ""),
            ref=str(arguments.get("ref") or ""),
        )
        return {
            "nonce": nonce,
            "rule": shield.fence_rule(nonce),
            "fenced": shield.fence(str(arguments.get("text") or ""), nonce, provenance=prov),
        }
    if name == "mask_pii":
        return {"masked": shield.mask_pii(str(arguments.get("text") or ""))}
    if name == "get_my_profile":
        person_id = str(arguments.get("person_id") or "").strip()
        requester_id = str(arguments.get("requester_id") or "").strip()
        is_dm = bool(arguments.get("is_dm", False))
        if not person_id or not is_dm or requester_id != person_id:
            return {"found": False, "hint": "", "reason": "dm_owner_only"}
        db_path = Path(arguments.get("db_path") or os.environ.get("IRIS_DB_PATH") or "store/iris.db")
        if not db_path.exists():
            return {"found": False, "hint": "", "reason": "no_db"}
        conn = db.connect(db_path)
        try:
            profile = onboarding.get_profile(
                conn, person_id=person_id, requester_id=requester_id, is_dm=is_dm
            )
        finally:
            conn.close()
        if profile is None:
            return {"found": False, "hint": "", "reason": "not_found_or_pending"}
        return {"found": True, "hint": onboarding.format_profile_hint(profile)}
    raise ValueError(f"Unknown MCP tool: {name!r}")


TOOL_MANIFEST = [
    {
        "name": "preflight_pr",
        "description": "Run Iris Stage 0 structural/AST preflight checks on a PR diff, body, and CI checks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "diff": {"type": "string"},
                "files": {"type": "array", "items": {"type": "string"}},
                "body": {"type": "string"},
                "checks": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["diff"],
        },
    },
    {
        "name": "validate_review",
        "description": "Validate structured review JSON, derive verdict in code, and render GitHub markdown.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "review": {"type": "object"},
                "touched_files": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["review"],
        },
    },
    {
        "name": "fence_untrusted",
        "description": "Wrap untrusted external text with a cryptographic nonce fence before feeding to an LLM.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "source_type": {"type": "string"},
                "author": {"type": "string"},
                "ref": {"type": "string"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "mask_pii",
        "description": "Mask emails, card numbers, phones, and formatted tax IDs in prose.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    {
        "name": "get_my_profile",
        "description": "Fetch a teammate's confirmed private communication profile (strictly DM-only and owner-only).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "person_id": {"type": "string"},
                "requester_id": {"type": "string"},
                "is_dm": {"type": "boolean"},
            },
            "required": ["person_id", "requester_id", "is_dm"],
        },
    },
]


def _jsonrpc_loop() -> None:
    """Minimal JSON-RPC 2.0 stdio loop compatible with MCP hosts (zero extra dependencies)."""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}
        if method == "initialize":
            result = {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "iris-harness", "version": "0.1.0"},
                "capabilities": {"tools": {}},
            }
        elif method == "tools/list":
            result = {"tools": TOOL_MANIFEST}
        elif method == "tools/call":
            try:
                out = handle_tool_call(params.get("name", ""), params.get("arguments") or {})
                result = {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}]}
            except Exception as exc:
                result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        else:
            continue
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}) + "\n")
        sys.stdout.flush()


def main() -> None:
    _jsonrpc_loop()


if __name__ == "__main__":
    main()
