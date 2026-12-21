"""Lightweight health, readiness, and Prometheus metrics HTTP server (localhost-bound by default)."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable


class MetricsRegistry:
    """Thread-safe minimal counter/gauge store rendered as Prometheus text exposition format."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, float] = {}
        self._gauges: dict[str, float] = {}
        self.started_at = time.time()

    def inc(self, name: str, value: float = 1.0) -> None:
        with self._lock:
            self._counters[name] = self._counters.get(name, 0.0) + value

    def set_gauge(self, name: str, value: float) -> None:
        with self._lock:
            self._gauges[name] = value

    def snapshot(self) -> dict[str, float]:
        with self._lock:
            return {
                "uptime_seconds": round(time.time() - self.started_at, 2),
                **self._counters,
                **self._gauges,
            }

    def render_prometheus(self) -> str:
        lines: list[str] = [
            f"iris_uptime_seconds {time.time() - self.started_at:.2f}",
        ]
        with self._lock:
            for k, v in sorted(self._counters.items()):
                lines.append(f"# TYPE {k} counter")
                lines.append(f"{k} {v}")
            for k, v in sorted(self._gauges.items()):
                lines.append(f"# TYPE {k} gauge")
                lines.append(f"{k} {v}")
        return "\n".join(lines) + "\n"


def start_health_server(
    *,
    host: str = "127.0.0.1",
    port: int = 9108,
    metrics: MetricsRegistry | None = None,
    ready_check: Callable[[], tuple[bool, dict]] | None = None,
) -> tuple[ThreadingHTTPServer, threading.Thread]:
    """Start /healthz, /readyz, and /metrics in a daemon thread."""
    reg = metrics or MetricsRegistry()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/healthz":
                self._json(200, {"status": "ok", "uptime_seconds": round(time.time() - reg.started_at, 2)})
            elif self.path == "/readyz":
                if ready_check is None:
                    self._json(200, {"ready": True})
                else:
                    ok, details = ready_check()
                    self._json(200 if ok else 503, {"ready": ok, **details})
            elif self.path == "/metrics":
                body = reg.render_prometheus().encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self._json(404, {"error": "not_found"})

        def _json(self, code: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer((host, port), Handler)
    thread = threading.Thread(target=server.serve_forever, name="iris-health", daemon=True)
    thread.start()
    return server, thread
