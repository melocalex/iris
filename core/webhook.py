"""HMAC-SHA256 verified GitHub webhook receiver for instant PR review & release triggers."""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable


def verify_github_signature(body: bytes, signature_header: str, secret: str) -> bool:
    """Constant-time verification of GitHub's `X-Hub-Signature-256` header."""
    if not secret or not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header.strip())


def parse_webhook_action(event_name: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize actionable GitHub webhook deliveries (`pull_request` and `issue_comment`)."""
    action = str(payload.get("action") or "")
    repo = str(((payload.get("repository") or {}).get("full_name")) or "")
    if not repo:
        return None
    if event_name == "pull_request" and action in ("opened", "synchronize", "reopened", "ready_for_review"):
        pr = payload.get("pull_request") or {}
        return {
            "kind": "pr_review",
            "repo": repo,
            "pr_number": int(pr.get("number") or 0),
            "head_sha": str(((pr.get("head") or {}).get("sha")) or ""),
            "draft": bool(pr.get("draft")),
        }
    if event_name == "issue_comment" and action == "created":
        issue = payload.get("issue") or {}
        if not issue.get("pull_request"):
            return None
        comment = payload.get("comment") or {}
        return {
            "kind": "pr_comment",
            "repo": repo,
            "pr_number": int(issue.get("number") or 0),
            "author": str(((comment.get("user") or {}).get("login")) or ""),
            "body": str(comment.get("body") or ""),
        }
    return None


def start_webhook_server(
    *,
    secret: str,
    on_action: Callable[[dict[str, Any]], None],
    host: str = "127.0.0.1",
    port: int = 9109,
    max_bytes: int = 5 * 1024 * 1024,
) -> tuple[ThreadingHTTPServer, threading.Thread]:
    """Run an HMAC-authenticated GitHub webhook endpoint at `POST /webhook/github`."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/webhook/github":
                self._reply(404, {"error": "not_found"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > max_bytes:
                self._reply(400, {"error": "invalid_content_length"})
                return
            raw = self.rfile.read(length)
            sig = self.headers.get("X-Hub-Signature-256") or ""
            if not verify_github_signature(raw, sig, secret):
                self._reply(401, {"error": "invalid_signature"})
                return
            event_name = self.headers.get("X-GitHub-Event") or ""
            payload = json.loads(raw.decode("utf-8"))
            parsed = parse_webhook_action(event_name, payload)
            if parsed is not None:
                on_action(parsed)
                self._reply(202, {"accepted": True, "kind": parsed["kind"]})
            else:
                self._reply(200, {"accepted": False, "reason": "ignored_event"})

        def _reply(self, code: int, obj: dict[str, Any]) -> None:
            data = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer((host, port), Handler)
    thread = threading.Thread(target=server.serve_forever, name="iris-webhook", daemon=True)
    thread.start()
    return server, thread
