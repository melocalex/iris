"""Run a local command with a time limit and an output limit."""
from __future__ import annotations

import os
import signal
import subprocess
import threading
from pathlib import Path


def bounded_output(
    command: list[str], *, env: dict[str, str], limit: int, timeout: float, cwd: Path | None = None
) -> tuple[bytes, int]:
    """Return the exit code and at most `limit` + 1 bytes of output, so a long result cannot fill the memory.

    More than `limit` bytes means that the output was cut and the process was stopped.
    """
    proc = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env=env, cwd=cwd, start_new_session=True,
    )
    expired = threading.Event()

    def stop() -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # the whole group: a tool can start its own processes
        except (ProcessLookupError, PermissionError):
            pass  # already gone: macOS answers `not permitted` for a process that has exited

    def expire() -> None:
        expired.set()
        stop()

    timer = threading.Timer(timeout, expire)
    timer.start()
    try:
        assert proc.stdout is not None
        raw = proc.stdout.read(limit + 1)
        if len(raw) > limit:
            stop()
        code = proc.wait()
    finally:
        timer.cancel()
        proc.stdout.close()
    if expired.is_set():
        raise TimeoutError(f"{command[0]} took longer than {timeout:g} seconds")
    return raw, code
