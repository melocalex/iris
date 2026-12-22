"""HMAC-SHA256 verified GitHub webhook receiver for instant PR review & release triggers."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

READ_TIMEOUT_S = 10.0  # a caller that sends nothing must not hold a thread


class _DeliveryCache:
    """Thread-safe bounded set of recently seen signed-body digests (replay protection)."""

    def __init__(self, max_size: int = 10_000) -> None:
        self._ids: OrderedDict[str, None] = OrderedDict()
        self._max = max_size
        self._lock = threading.Lock()

    def add(self, delivery_id: str) -> bool:
        """Record `delivery_id` (a body digest); returns False if it was already seen."""
        with self._lock:
            if delivery_id in self._ids:
                return False
            self._ids[delivery_id] = None
            if len(self._ids) > self._max:
                self._ids.popitem(last=False)
            return True

    def discard(self, delivery_id: str) -> None:
        """Forget a digest so a legitimate GitHub "Redeliver" of a failed delivery is processed again."""
        with self._lock:
            self._ids.pop(delivery_id, None)


def verify_github_signature(body: bytes, signature_header: str, secret: str) -> bool:
    """Constant-time verification of GitHub's `X-Hub-Signature-256` header."""
    if not secret or not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header.strip())


def parse_webhook_action(event_name: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize the GitHub webhook deliveries that can give Iris something to do."""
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
    if event_name == "pull_request_review_comment" and action == "created":
        if not (payload.get("comment") or {}).get("in_reply_to_id"):
            return None
        return {"kind": "pr_reply", "repo": repo, "pr_number": int((payload.get("pull_request") or {}).get("number") or 0)}
    if event_name == "check_suite" and action == "completed":
        return {"kind": "checks_done", "repo": repo}
    return None


def start_webhook_server(
    *,
    secret: str,
    on_action: Callable[[dict[str, Any]], None],
    host: str = "127.0.0.1",
    port: int = 9109,
    max_bytes: int = 5 * 1024 * 1024,
    max_workers: int = 4,
    max_backlog: int = 100,
) -> tuple[ThreadingHTTPServer, threading.Thread]:
    """Run an HMAC-authenticated GitHub webhook endpoint at `POST /webhook/github`."""
    seen_deliveries = _DeliveryCache()
    workers = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="iris-webhook-action")
    backlog = threading.BoundedSemaphore(max_backlog)

    def _run_action(parsed: dict[str, Any], digest: str) -> None:
        try:
            on_action(parsed)
        except Exception:  # noqa: BLE001 - one bad delivery must not kill the worker
            # Forget it so a legitimate GitHub "Redeliver" of this failed delivery is processed again.
            seen_deliveries.discard(digest)
            logging.getLogger("iris.webhook").exception("webhook action failed: %s", parsed.get("kind"))
        finally:
            backlog.release()

    class Handler(BaseHTTPRequestHandler):
        timeout = READ_TIMEOUT_S

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/webhook/github":
                self._reply(404, {"error": "not_found"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length <= 0 or length > max_bytes:
                self._reply(400, {"error": "invalid_content_length"})
                return
            raw = self.rfile.read(length)
            sig = self.headers.get("X-Hub-Signature-256") or ""
            if not verify_github_signature(raw, sig, secret):
                self._reply(401, {"error": "invalid_signature"})
                return
            # A captured, validly signed delivery must not be replayable. Key on the signed body, not on
            # `X-GitHub-Delivery`, which is outside the HMAC and can be changed freely by a replayer.
            digest = hashlib.sha256(raw).hexdigest()
            if not seen_deliveries.add(digest):
                self._reply(200, {"accepted": False, "reason": "duplicate_delivery"})
                return
            event_name = self.headers.get("X-GitHub-Event") or ""
            try:
                payload = json.loads(raw.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("payload must be a JSON object")
                parsed = parse_webhook_action(event_name, payload)
            except (ValueError, TypeError):
                self._reply(400, {"error": "invalid_payload"})
                return
            if parsed is None:
                self._reply(200, {"accepted": False, "reason": "ignored_event"})
                return
            # Bounded backlog: a burst cannot pile up unbounded work behind the HTTP threads.
            if not backlog.acquire(blocking=False):
                seen_deliveries.discard(digest)  # let GitHub "Redeliver" it later
                self._reply(503, {"error": "busy"})
                return
            # Acknowledge first (GitHub times out deliveries after 10s), then run on the worker pool.
            self._reply(202, {"accepted": True, "kind": parsed["kind"]})
            workers.submit(_run_action, parsed, digest)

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
