"""Live daemon supervisor: health server, periodic loops, and graceful SIGTERM drain."""
from __future__ import annotations

import logging
import signal
import threading
from typing import Callable

from . import health

log = logging.getLogger("iris.daemon")


class Supervisor:
    """Coordinates background loops (watcher, scheduler, maintenance, clones) with graceful shutdown."""

    def __init__(
        self,
        *,
        health_enabled: bool = True,
        health_host: str = "127.0.0.1",
        health_port: int = 9108,
        shutdown_grace_s: float = 15.0,
    ) -> None:
        self.stop_event = threading.Event()
        self.metrics = health.MetricsRegistry()
        self.health_enabled = health_enabled
        self.health_host = health_host
        self.health_port = health_port
        self.shutdown_grace_s = shutdown_grace_s
        self._tasks: list[tuple[str, float, Callable[[], None]]] = []
        self._threads: list[threading.Thread] = []
        self._server = None
        self._ok: dict[str, bool] = {}

    def add_periodic(self, name: str, interval_s: float, fn: Callable[[], None]) -> None:
        if interval_s <= 0:
            raise ValueError(f"Task {name!r} interval must be positive")
        self._tasks.append((name, interval_s, fn))

    def install_signal_handlers(self) -> None:
        def _handle(signum: int, _frame) -> None:
            log.info("Received signal %s; draining gracefully", signum)
            self.stop_event.set()

        signal.signal(signal.SIGTERM, _handle)
        signal.signal(signal.SIGINT, _handle)

    def _run_loop(self, name: str, interval_s: float, fn: Callable[[], None]) -> None:
        while not self.stop_event.is_set():
            try:
                fn()
                self._ok[name] = True
                self.metrics.inc(f"iris_task_{name}_ok_total")
            except Exception as exc:
                self._ok[name] = False
                self.metrics.inc(f"iris_task_{name}_error_total")
                log.exception("Background task %s failed: %s", name, exc)
            self.stop_event.wait(interval_s)

    def readiness(self):
        waiting = [name for name, _, _ in self._tasks if not self._ok.get(name)]
        return not self.stop_event.is_set() and not waiting, {"tasks": len(self._tasks), "waiting": waiting}

    def start(self) -> None:
        if self.health_enabled:
            self._server, _ = health.start_health_server(
                host=self.health_host,
                port=self.health_port,
                metrics=self.metrics,
                ready_check=self.readiness,
            )
        for name, interval_s, fn in self._tasks:
            t = threading.Thread(target=self._run_loop, args=(name, interval_s, fn), name=f"iris-{name}", daemon=False)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self.stop_event.set()
        for t in self._threads:
            t.join(timeout=self.shutdown_grace_s)
        if self._server is not None:
            self._server.shutdown()
            self._server = None

    def run_forever(self) -> None:
        self.install_signal_handlers()
        self.start()
        try:
            while not self.stop_event.is_set():
                self.stop_event.wait(0.5)
        finally:
            self.stop()
