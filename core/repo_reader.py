"""Read one repository at one commit, straight from git objects.

The commit comes from a pull request, so its author controls every byte. For that reason:
- Nothing is checked out. No hook, filter, or submodule of the repository runs.
- A path from the model is looked up in the commit's own file list. It never reaches a git command line
  before that lookup, and secret paths and symlinks are not in the list.
- Search uses `git grep` on the commit. GitHub code search covers the default branch only, and an archive
  obeys `export-ignore`, so the author could hide a caller from the reviewer.
- Every result has a size limit.
"""
from __future__ import annotations

import base64
import re
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import claude_cli, secrets
from .process import bounded_output

MAX_FILE_BYTES = 1_000_000
MAX_READ_LINES = 400
MAX_READ_CHARS = 20_000
MAX_DIR_ENTRIES = 200
MAX_MATCHES = 50
MAX_LINE_CHARS = 240
MAX_DIFF_BYTES = 20_000_000
_MAX_GREP_BYTES = 1_000_000
_SHA_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def _env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """No provider keys and no user or system git configuration (aliases, helpers, URL rewrites)."""
    return secrets.scrubbed_env(
        extra={
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_LITERAL_PATHSPECS": "1",
            **(extra or {}),
        }
    )


def _git(git_dir: Path, *args: str, env: dict[str, str] | None = None, timeout: int = 30) -> bytes:
    proc = subprocess.run(
        ["git", "-C", str(git_dir), *args], capture_output=True, timeout=timeout, env=_env(env)
    )
    if proc.returncode != 0:
        detail = secrets.redact(proc.stderr.decode("utf-8", "replace").strip())[:200]
        raise RuntimeError(f"git {args[0]} failed: {detail}")
    return proc.stdout


def _token_env(token: str) -> dict[str, str]:
    """Pass the token through the environment: command lines are visible to other local users."""
    if not token:
        return {}
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
    }


def check_sha(sha: str) -> None:
    if not _SHA_RE.fullmatch(sha):
        raise ValueError("A full commit SHA is required")


def open_commit(git_dir: Path, remote: str, sha: str, *, token: str = "") -> RepoReader:
    """Fetch exactly `sha` into the bare cache at `git_dir` when it is missing, then open it."""
    check_sha(sha)
    with claude_cli.clone_lock(git_dir):
        if not (git_dir / "HEAD").exists():
            git_dir.mkdir(parents=True, exist_ok=True)
            _git(git_dir, "init", "-q", "--bare")
        try:
            _git(git_dir, "cat-file", "-e", f"{sha}^{{commit}}")
        except RuntimeError:
            _git(
                git_dir, "fetch", "-q", "--no-tags", "--depth=1", remote, sha,
                env=_token_env(token), timeout=180,
            )
    return RepoReader(git_dir, sha)


@dataclass(frozen=True)
class Change:
    """One changed file: its old and new name as git stores them, and its block of the diff."""

    paths: tuple[str, ...]
    block: str


class RepoReader:
    def __init__(self, git_dir: Path, sha: str) -> None:
        self.git_dir = git_dir
        self.sha = sha
        self._files: dict[str, tuple[str, int]] = {}  # path -> (blob id, size)
        self._batch: subprocess.Popen[bytes] | None = None
        for record in _git(git_dir, "ls-tree", "-r", "-z", "--long", sha, timeout=60).split(b"\0"):
            meta, _, name = record.partition(b"\t")
            fields = meta.split()
            if len(fields) != 4 or fields[1] != b"blob" or fields[0] == b"120000":
                continue
            try:
                path = name.decode("utf-8")
            except UnicodeDecodeError:
                continue
            if not secrets.is_secret_path(path):
                self._files[path] = (fields[2].decode("ascii"), int(fields[3]))

    @contextmanager
    def batch(self, timeout: int = 120) -> Iterator[None]:
        """Read all files of this block with one git process. One process for each file is slow for a large PR."""
        proc = subprocess.Popen(
            ["git", "-C", str(self.git_dir), "cat-file", "--batch"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_env(),
        )
        timer = threading.Timer(timeout, proc.kill)
        timer.start()
        self._batch = proc
        try:
            yield
        finally:
            self._batch = None
            timer.cancel()
            proc.kill()
            proc.communicate()

    def _blob(self, blob: str, size: int, keep: int) -> bytes:
        """Return the first `keep` bytes of one blob."""
        if self._batch is None:
            return _git(self.git_dir, "cat-file", "blob", blob)[:keep]
        assert self._batch.stdin is not None and self._batch.stdout is not None
        self._batch.stdin.write(f"{blob}\n".encode())
        self._batch.stdin.flush()
        if self._batch.stdout.readline() != f"{blob} blob {size}\n".encode():
            raise RuntimeError("git cat-file failed")
        raw = self._batch.stdout.read(min(keep, size))
        left = size + 1 - len(raw)  # git writes a newline after the content
        while left and (skipped := self._batch.stdout.read(min(left, 1_000_000))):
            left -= len(skipped)
        if left:
            raise RuntimeError("git cat-file stopped")
        return raw

    def _is_dir(self, path: str) -> bool:
        return any(name.startswith(f"{path}/") for name in self._files)

    def _content(self, path: str) -> bytes:
        entry = self._files.get(path)
        if entry is None:
            raise FileNotFoundError("No readable file at this path in this commit")
        blob, size = entry
        if size > MAX_FILE_BYTES:
            raise ValueError(f"File is too large to read ({size} bytes)")
        raw = self._blob(blob, size, MAX_FILE_BYTES)
        if b"\0" in raw:
            raise ValueError("File is binary")
        return raw

    def first_bytes(self, path: str) -> bytes | None:
        """Return the start of one file of any size, or None when this commit has no such file."""
        return self._blob(*self._files[path], 16) if path in self._files else None

    def source(self, path: str) -> str:
        """Return one whole text file for Stage 0, decoded like `GitHubApp.get_source`."""
        return self._content(path).decode("utf-8-sig")

    def read(self, path: str, start_line: int = 1, end_line: int | None = None) -> str:
        """Return numbered lines of one text file."""
        lines = self._content(path).decode("utf-8", "replace").splitlines()
        first = max(1, int(start_line))
        last = min(len(lines), int(end_line) if end_line else len(lines), first + MAX_READ_LINES - 1)
        shown: list[str] = []
        used = 0
        for number in range(first, last + 1):
            text = f"{number}: {lines[number - 1]}"
            used += len(text) + 1
            if used > MAX_READ_CHARS:
                last = number - 1
                break
            shown.append(text)
        return "\n".join([f"[lines {first}-{last} of {len(lines)}]", *shown])

    def changes(self, base: str) -> list[Change]:
        """Return the diff from commit `base`, one entry for each changed file. `base` must be in the cache.

        The cache has no working tree, so a `.gitattributes` file of the PR cannot turn a source file into a binary.
        """
        check_sha(base)
        names = self._diff(base, "--name-status", "-z").split(b"\0")[:-1]
        blocks = re.split(r"(?m)^(?=diff --git )", self._diff(base, "--patch").decode("utf-8", "replace"))[1:]
        out, at, used = [], 0, 0
        while at < len(names):
            status, count = names[at][:1], 2 if names[at][:1] in b"RC" else 1
            paths = tuple(name.decode("utf-8", "replace") for name in names[at + 1:at + 1 + count])
            size = 2 if status == b"T" else 1  # a file that becomes a symlink: one block deletes, one adds
            out.append(Change(paths, "".join(blocks[used:used + size])))
            at, used = at + 1 + count, used + size
        if used != len(blocks):
            raise RuntimeError("The diff does not match its list of files")
        return out

    def _diff(self, base: str, *options: str) -> bytes:
        command = [
            "git", "-C", str(self.git_dir), "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--find-renames",
            *options, base, self.sha, "--",
        ]
        raw, code = bounded_output(command, env=_env(), limit=MAX_DIFF_BYTES, timeout=60)
        if len(raw) > MAX_DIFF_BYTES:
            raise ValueError(f"The diff is larger than {MAX_DIFF_BYTES} bytes")
        if code != 0:
            raise RuntimeError("git diff failed")
        return raw

    def list_dir(self, path: str = "") -> str:
        """Return the direct children of one directory. Directories end with a slash."""
        base = path.strip("/")
        prefix = f"{base}/" if base else ""
        children = {
            head + ("/" if sep else "")
            for name in self._files
            if name.startswith(prefix)
            for head, sep, _ in (name[len(prefix):].partition("/"),)
        }
        if not children:
            raise FileNotFoundError("No readable directory at this path in this commit")
        shown = sorted(children)[:MAX_DIR_ENTRIES]
        more = len(children) - len(shown)
        return "\n".join(shown + ([f"[{more} more entries not shown]"] if more else []))

    def search(self, text: str, path: str = "") -> str:
        """Find a fixed string (not a pattern) in all text files, or below `path`."""
        if not text.strip() or "\n" in text or "\0" in text or len(text) > 200:
            raise ValueError("Search text must be one non-empty line of at most 200 characters")
        base = path.strip("/")
        if base and base not in self._files and not self._is_dir(base):
            raise FileNotFoundError("No readable path to search in this commit")
        command = ["git", "-C", str(self.git_dir), "grep", "-n", "-I", "-F", "-z", "-e", text, self.sha]
        if base:
            command += ["--", base]
        hits: list[str] = []
        complete = True
        raw = _bounded_output(command)
        if len(raw) > _MAX_GREP_BYTES:
            complete = False
        for record in raw[:_MAX_GREP_BYTES].split(b"\n"):
            # `<sha>:<path>\0<line>\0<text>`; older git versions put `:` after the line number.
            match = re.match(rb"[0-9a-f]+:(.+?)\0(\d+)[\0:](.*)", record, re.S)
            if not match:
                continue
            name = match[1].decode("utf-8", "replace")
            if name not in self._files:  # secret paths and undecodable names
                continue
            if len(hits) == MAX_MATCHES:
                complete = False
                break
            line = match[3].decode("utf-8", "replace").strip()[:MAX_LINE_CHARS]
            hits.append(f"{name}:{int(match[2])}: {line}")
        if not complete:
            hits.append("[more matches exist: use a longer text or a path]")
        return "\n".join(hits) or "[no match in this commit]"


def _bounded_output(command: list[str], *, timeout: int = 20) -> bytes:
    """Read at most the grep limit plus one byte, so a common word cannot fill the memory."""
    try:
        raw, code = bounded_output(command, env=_env(), limit=_MAX_GREP_BYTES, timeout=timeout)
    except TimeoutError:
        raise TimeoutError("Search took too long: use a longer text or a path") from None
    if code not in (0, 1) and len(raw) <= _MAX_GREP_BYTES:  # 1 means no match
        raise RuntimeError("Search failed")
    return raw
