"""Live daemon supervisor: health server, periodic loops, and graceful SIGTERM drain."""
from __future__ import annotations

import logging
import signal
import threading
import time
from typing import Any, Callable

from . import health

log = logging.getLogger("iris.daemon")

WAKE_SETTLE_S = 3.0  # one push sends several events, and GitHub can serve the new data a moment later
WAKE_GAP_S = 30.0  # events start at most one run in this time, so a burst cannot use up the API rate limit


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
        self._wakes: dict[str, threading.Event] = {}
        self._server = None
        self.servers: list[Any] = []  # other HTTP servers to close at the end
        self._ok: dict[str, bool] = {}

    def add_periodic(self, name: str, interval_s: float, fn: Callable[[], None]) -> None:
        if interval_s <= 0:
            raise ValueError(f"Task {name!r} interval must be positive")
        self._tasks.append((name, interval_s, fn))
        self._wakes[name] = threading.Event()

    def wake(self, name: str) -> None:
        """Run a periodic task soon, in its own thread, instead of at the end of its interval."""
        self._wakes[name].set()

    def install_signal_handlers(self) -> None:
        def _handle(signum: int, _frame) -> None:
            log.info("Received signal %s; draining gracefully", signum)
            self.stop_event.set()

        signal.signal(signal.SIGTERM, _handle)
        signal.signal(signal.SIGINT, _handle)

    def _run_loop(self, name: str, interval_s: float, fn: Callable[[], None]) -> None:
        wake = self._wakes[name]
        while not self.stop_event.is_set():
            wake.clear()  # before the run: an event that arrives during it starts another one
            started = time.monotonic()
            try:
                fn()
                self._ok[name] = True
                self.metrics.inc(f"iris_task_{name}_ok_total")
            except Exception as exc:
                self._ok[name] = False
                self.metrics.inc(f"iris_task_{name}_error_total")
                log.exception("Background task %s failed: %s", name, exc)
            if not self.stop_event.is_set() and wake.wait(interval_s):
                self.stop_event.wait(max(WAKE_SETTLE_S, WAKE_GAP_S - (time.monotonic() - started)))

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
        for server in self.servers:  # first: a delivery accepted from here on would be lost
            server.shutdown()
            server.server_close()
        self.servers.clear()
        for wake in self._wakes.values():
            wake.set()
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
