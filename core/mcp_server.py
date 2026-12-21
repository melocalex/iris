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


def handle_tool_call(
    name: str, arguments: dict[str, Any], *, environ: dict[str, str] | None = None
) -> dict[str, Any]:
    """Dispatch a single MCP tool call (pure function for easy offline testing)."""
    env = os.environ if environ is None else environ
    if name == "preflight_pr":
        return analyze_pr(
            str(arguments.get("diff") or ""),
            files=list(arguments.get("files") or []),
            body=str(arguments.get("body") or ""),
            checks=list(arguments.get("checks") or []),
        )
    if name == "validate_review":
        touched = set(arguments.get("touched_files") or [])
        alerts = list(arguments.get("stage0_alerts") or [])
        truncated = bool(arguments.get("diff_truncated", False))
        gaps = ()
        stage0_source = "caller"
        if arguments.get("diff") or arguments.get("body") or arguments.get("checks"):
            # Run Stage 0 here so a manipulated model cannot simply omit the deterministic alerts.
            stage0 = analyze_pr(
                str(arguments.get("diff") or ""),
                body=str(arguments.get("body") or ""),
                checks=list(arguments.get("checks") or []),
            )
            alerts = list(stage0["alerts"]) + (alerts if not arguments.get("diff") else [])
            truncated = bool(stage0["diff_truncated"]) or (truncated and not arguments.get("diff"))
            if arguments.get("diff"):
                # The diff defines the touched files; caller-supplied paths could keep an
                # invented blocker "on a PR file" that the PR never touched.
                touched = set(stage0["touched_files"])
            gaps = tuple(stage0["coverage_gaps"])
            stage0_source = "server"
        res = review.validate_review_dict(
            dict(arguments.get("review") or {}),
            touched_files=touched or None,
            stage0_alerts=alerts,
            diff_truncated=truncated,
            # No diff means nothing to verify evidence against: keep None so blockers are not all
            # downgraded as "not in the diff" (an empty string would parse as a diff with no lines).
            diff=str(arguments["diff"]) if arguments.get("diff") else None,
            coverage_gaps=gaps,
        )
        return {
            "verdict": res.verdict,
            "coverage": res.coverage,
            "stage0_source": stage0_source,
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
        # Identity comes from the MCP server's own launch config (set by the human who installed it),
        # never from tool arguments, which the model fills in and a prompt injection can forge.
        owner_id = str(env.get("IRIS_MCP_OWNER_ID") or "").strip()
        if not owner_id:
            return {"found": False, "hint": "", "reason": "owner_not_configured"}
        claimed = str(arguments.get("person_id") or owner_id).strip()
        is_dm = arguments.get("is_dm") is True
        if not is_dm or claimed != owner_id:
            return {"found": False, "hint": "", "reason": "dm_owner_only"}
        person_id = requester_id = owner_id
        db_path = Path(env.get("IRIS_DB_PATH") or "store/iris.db")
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
                "diff": {
                    "type": "string",
                    "description": "The PR's unified diff. When given, Stage 0 runs inside this tool and its alerts "
                    "are merged in code (recommended).",
                },
                "body": {"type": "string"},
                "checks": {"type": "array", "items": {"type": "object"}},
                "touched_files": {"type": "array", "items": {"type": "string"}},
                "stage0_alerts": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Used only without `diff`: the `alerts` from preflight_pr, as passed by the caller.",
                },
                "diff_truncated": {
                    "type": "boolean",
                    "description": "Used only without `diff`: the `diff_truncated` flag from preflight_pr.",
                },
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
        "description": (
            "Fetch the confirmed private communication profile of this server's configured owner "
            "(IRIS_MCP_OWNER_ID). Only in a 1:1 DM with that owner."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "is_dm": {"type": "boolean"},
            },
            "required": ["is_dm"],
        },
    },
]


def _jsonrpc_loop() -> None:
    """Minimal JSON-RPC 2.0 stdio loop compatible with MCP hosts (zero extra dependencies)."""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            if not isinstance(req, dict):
                raise ValueError("request must be a JSON object")
        except ValueError:
            _write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}
        if "id" not in req:
            continue  # notification (e.g. notifications/initialized): never answered
        if method == "ping":
            result = {}
        elif method == "initialize":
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
            _write({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})
            continue
        _write({"jsonrpc": "2.0", "id": req_id, "result": result})


def _write(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def main() -> None:
    _jsonrpc_loop()


if __name__ == "__main__":
    main()
