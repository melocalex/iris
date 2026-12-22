"""MCP stdio server exposing Iris's deterministic Python harness to OpenBot and any MCP host.

Allows OpenBot to drive the LLM/conversation while Iris's Python harness still enforces
Stage 0 structural preflight, Shield nonce-fencing, structured review validation, hybrid RAG,
report aggregation, and sandboxed auditing.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from agents.iris.preflight import analyze_pr
from core import db, github_app, onboarding, repo_reader, review, secrets, shield
from core.config import parse_list

# The host sends the whole diff in one call. There are no batches here, unlike in the watcher.
DIFF_LIMIT = 96_000


class _CommitFiles:
    """Give Stage 0 the changed files at the PR commit, so that it parses whole files and not pieces.

    A model writes `repo` and `head_sha`. `repo` is only a key in the operator's list. Stage 0 compares each file
    with the diff, and a difference is a coverage gap. The tools never return the text of a file.
    """

    def __init__(self, arguments: dict[str, Any], env: Any) -> None:
        self.repo, self.sha, self.env = str(arguments.get("repo") or ""), str(arguments.get("head_sha") or ""), env
        self.problem = ""
        self._reader: repo_reader.RepoReader | None = None

    def _open(self) -> repo_reader.RepoReader:
        allowed = {name.lower(): name for name in parse_list(self.env.get("IRIS_MCP_REPOS"))}
        repo = allowed.get(self.repo.lower())
        if repo is None:
            raise ValueError("the repository is not in IRIS_MCP_REPOS")
        repo_reader.check_sha(self.sha)  # before the token: a wrong value must not start a call to GitHub
        token = ""
        if app_id := secrets.get_secret("GITHUB_APP_ID", environ=self.env):
            token = github_app.GitHubApp(
                app_id,
                secrets.get_secret("GITHUB_APP_INSTALLATION_ID", required=True, environ=self.env),
                secrets.get_secret("GITHUB_APP_PRIVATE_KEY_PATH", required=True, environ=self.env),
                permissions={"metadata": "read", "contents": "read"},
            ).token()
        # Not the folder of the watcher: `clone_lock` works inside one process only.
        cache = Path(self.env.get("IRIS_CLONES_DIR") or "store/clones") / "_mcp" / f"{repo}.git"
        return repo_reader.open_commit(cache, f"https://github.com/{repo}.git", self.sha, token=token)

    def __call__(self, path: str) -> str:
        if self._reader is None:
            if self.problem:
                raise RuntimeError(self.problem)
            try:
                self._reader = self._open()
            except Exception as exc:
                # The gap goes to a public comment. An error of git or of the system can hold a local path.
                self.problem = str(exc) if type(exc) is ValueError else type(exc).__name__
                logging.getLogger("iris.mcp").warning("commit files: %s", secrets.redact(str(exc))[:300])
                raise
        return self._reader.source(path)


def _stage0(arguments: dict[str, Any], env: Any, *, files: list[str] | None = None) -> dict[str, Any]:
    source = _CommitFiles(arguments, env) if arguments.get("repo") or arguments.get("head_sha") else None
    result = analyze_pr(
        str(arguments.get("diff") or ""),
        files=files,
        body=str(arguments.get("body") or ""),
        checks=list(arguments.get("checks") or []),
        load_source=source,
        diff_limit=DIFF_LIMIT,
    )
    if source is not None and source.problem:
        result["coverage_gaps"].insert(0, f"Files at the PR commit were not read: {source.problem}")
    return result


def handle_tool_call(
    name: str, arguments: dict[str, Any], *, environ: dict[str, str] | None = None
) -> dict[str, Any]:
    """Dispatch a single MCP tool call (pure function for easy offline testing)."""
    env = os.environ if environ is None else environ
    if name == "preflight_pr":
        return _stage0(arguments, env, files=list(arguments.get("files") or []))
    if name == "validate_review":
        touched = set(arguments.get("touched_files") or [])
        alerts = list(arguments.get("stage0_alerts") or [])
        truncated = bool(arguments.get("diff_truncated", False))
        gaps = ()
        stage0_source = "caller"
        if arguments.get("diff") or arguments.get("body") or arguments.get("checks"):
            # Run Stage 0 here so a manipulated model cannot simply omit the deterministic alerts.
            stage0 = _stage0(arguments, env)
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


_COMMIT = {
    "repo": {
        "type": "string",
        "description": "owner/name of the repository. With `head_sha`, Iris reads the changed files at that commit "
        "itself. Without both, a change inside a Python file often has a coverage gap.",
    },
    "head_sha": {"type": "string", "description": "Full SHA of the PR head commit that the diff shows."},
}
_TEXTS = {"type": "array", "items": {"type": "string"}}
_REVIEW = {
    "coverage": {"type": "string", "enum": ["complete", "partial"]},
    "coverage_notes": {
        **_TEXTS,
        "description": "Only what the review needs and you did not read: a changed file, a caller, a cut part. "
        "Each entry makes coverage partial. Leave it empty when you read everything.",
    },
    "review_notes": {
        **_TEXTS,
        "description": "Other remarks about your work, for example that you did not run the code of the PR, or which "
        "layers ran. The review shows them. A remark does not change coverage or the verdict.",
    },
    "summary": {"type": "string"},
    "findings": {
        "type": "array",
        "items": {"type": "object"},
        "description": "Each with id, severity (blocker | fix | suggestion), category, claim, mechanism, scenario, fix, "
        "path, line (RIGHT side) and evidence (the exact added source line, without +). `code_suggestion` is optional: a "
        "replacement of exactly that line.",
    },
    "prior_findings": {"type": "array", "items": {"type": "object"}},
    "question": {"type": "string"},
    "before_merge": _TEXTS,
    "good": {"type": "string"},
    "capabilities": _TEXTS,
    "unmapped": _TEXTS,
}

TOOL_MANIFEST = [
    {
        "name": "preflight_pr",
        "description": "Run Iris Stage 0 structural/AST preflight checks on a PR diff, body, and CI checks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "diff": {"type": "string"},
                **_COMMIT,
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
                "review": {"type": "object", "properties": _REVIEW},
                "diff": {
                    "type": "string",
                    "description": "The PR's unified diff. When given, Stage 0 runs inside this tool and its alerts "
                    "are merged in code (recommended).",
                },
                **_COMMIT,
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
