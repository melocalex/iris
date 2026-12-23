"""Hand out one pull request of any size to an MCP host, in parts.

GitHub returns no diff for more than 300 files, and a host cannot send a large diff in one call. Here Iris makes the
diff from git objects. The author of the PR controls the content, and a model writes the tool arguments:
- The model names a repository and a PR number. The credential of the operator is only for a repository in the
  operator's list. Iris reads any other one without a credential, so she sees only what is public.
- GitHub names the commits. A base from the model could make the diff smaller and hide a change.
- `Pull.read` holds the parts that this process handed out. A missing part makes coverage partial. No argument can
  add a part, and a new process or a new commit starts again. It does not prove that the model read the text.
- Text that Iris does not hand out is a coverage gap: a file with a secret name, or a binary that is not media.
- Stage 0 also reads a file with a secret name, so that a name cannot hide a blocker. No answer shows its text, and
  no answer tells if a quote of it is right.
"""
from __future__ import annotations

import json
import logging
import re
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agents.iris.preflight import path_rank

from . import github_app, repo_reader, secrets, shield
from .config import parse_list
from .review.diff import git_path

PART_CHARS = 32_000  # an MCP host can cut a long tool result, and JSON adds to the text
MAX_OPEN = 8
_REPO = re.compile(r"[A-Za-z0-9-]+/(?!\.\.?$)[A-Za-z0-9._-]+")
CUT = " [this line continues in the next piece]"
_MEDIA = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp", ".ico", ".icns", ".tif", ".tiff", ".psd",
    ".ttf", ".otf", ".woff", ".woff2", ".eot", ".mp3", ".ogg", ".wav", ".flac", ".m4a", ".mp4", ".mov", ".webm",
)
# The author picks the name, so the content must agree: PNG, JPEG, GIF, RIFF (WebP, AVI, WAV), icons, TIFF, PSD, fonts, audio.
_MEDIA_START = (
    b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"RIFF", b"BM", b"\0\0\1\0", b"icns", b"II*\0", b"MM\0*", b"8BPS",
    b"\0\1\0\0", b"OTTO", b"wOFF", b"wOF2", b"ID3", b"\xff\xfb", b"\xff\xf3", b"OggS", b"fLaC", b"\x1aE\xdf\xa3",
)
HIDDEN = "Stage 0 found a problem here. The name of the file is typical for secrets, so the text is not shown."
_DATA = (".json", ".jsonl", ".geojson", ".csv", ".tsv", ".svg")


@dataclass
class Pull:
    """One pull request at one commit."""

    repo: str
    number: int
    head: str
    base: str
    body: str
    reader: repo_reader.RepoReader
    diff: str = ""  # only for Stage 0: it has the files with a secret name
    evidence: str = ""  # the diff without these files: a quote is compared with this text
    named: set[str] = field(default_factory=set)  # the files in `evidence`, as Stage 0 reads their names
    file_count: int = 0
    media: int = 0
    parts: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    read: set[int] = field(default_factory=set)

    def unread(self) -> list[str]:
        missing = len(self.parts) - len(self.read)
        if not missing:
            return []
        return [f"{missing} of {len(self.parts)} parts of the diff {'was' if missing == 1 else 'were'} not read"]

    def hide(self, alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Keep each alert, but its text only for a file that Iris can show. An alert can quote the code."""
        kept = ("severity", "category", "path", "line", "file_line")
        return [
            alert if alert.get("path") is None or alert["path"] in self.named
            else {**{key: alert[key] for key in kept if key in alert}, "message": HIDDEN}
            for alert in alerts
        ]

    def remarks(self) -> list[str]:
        return [f"Images, fonts, audio and video have no text to review: {self.media}"] if self.media else []


_OPEN: dict[tuple[str, int], Pull] = {}


def allowed(repo: Any, env: Any) -> str:
    """Return the operator's name of the repository. The argument is only a key in that list."""
    names = {name.lower(): name for name in parse_list(env.get("IRIS_MCP_REPOS"))}
    name = names.get(str(repo or "").lower())
    if name is None:
        raise ValueError("the repository is not in IRIS_MCP_REPOS")
    return name


def app(env: Any, **permissions: str) -> github_app.GitHubApp | None:
    """The GitHub App of the operator with a read-only token, or None: a public repository needs no credential."""
    app_id = secrets.get_secret("GITHUB_APP_ID", environ=env)
    if not app_id:
        return None
    return github_app.GitHubApp(
        app_id,
        secrets.get_secret("GITHUB_APP_INSTALLATION_ID", required=True, environ=env),
        secrets.get_secret("GITHUB_APP_PRIVATE_KEY_PATH", required=True, environ=env),
        permissions={"metadata": "read", "contents": "read", **permissions},
    )


def open_commit(repo: str, sha: str, client: github_app.GitHubApp | None, env: Any) -> repo_reader.RepoReader:
    # Not the folder of the watcher: `clone_lock` works inside one process only.
    cache = Path(env.get("IRIS_CLONES_DIR") or "store/clones") / "_mcp" / f"{repo}.git"
    token = client.token() if client else ""
    return repo_reader.open_commit(cache, f"https://github.com/{repo}.git", sha, token=token)


def _get(client: github_app.GitHubApp | None, path: str) -> Any:
    if client:
        return client.request("GET", path)
    request = urllib.request.Request(
        f"{github_app.GITHUB_API}{path}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "iris-agent/0.1"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def _whole(value: Any) -> int:
    """A number from a tool argument, or 0. Some hosts send 7.0 for 7."""
    return int(value) if type(value) in (int, float) and value == value // 1 else 0


def _key(arguments: dict[str, Any]) -> tuple[str, int]:
    repo, number = arguments.get("repo"), _whole(arguments.get("number"))
    if not isinstance(repo, str) or not _REPO.fullmatch(repo):
        raise ValueError("repo is the owner/name of the repository")
    if number < 1:
        raise ValueError("number is the number of the pull request")
    return repo.lower(), number


def refresh(arguments: dict[str, Any], env: Any) -> Pull:
    """Ask GitHub for the commits of the PR. The parts that were read stay read while the commits are the same."""
    key = repo, number = _key(arguments)
    listed = repo in (name.lower() for name in parse_list(env.get("IRIS_MCP_REPOS")))
    try:
        client = app(env, pull_requests="read") if listed else None
        data = _get(client, f"/repos/{repo}/pulls/{number}")
        repo = str(data["base"]["repo"]["full_name"])
        if not _REPO.fullmatch(repo):  # it becomes a URL and a path
            raise RuntimeError("GitHub returned a wrong repository name")
        head, body = str(data["head"]["sha"]), str(data.get("body") or "")
        tip = str(data["base"]["sha"])
        repo_reader.check_sha(head)
        repo_reader.check_sha(tip)
        # The second page has the merge base without the list of files.
        base = str(_get(client, f"/repos/{repo}/compare/{tip}...{head}?per_page=1&page=2")["merge_base_commit"]["sha"])
        pull = _OPEN.get(key)
        if pull is None or (pull.head, pull.base) != (head, base):
            open_commit(repo, base, client, env)
            pull = Pull(repo, number, head, base, body, open_commit(repo, head, client, env))
            with pull.reader.batch():
                _plan(pull)
    except Exception as exc:
        if type(exc) is ValueError:
            raise
        # An error of git or of the system can hold a local path.
        logging.getLogger("iris.mcp").warning("pull request: %s", secrets.redact(str(exc))[:300])
        code = re.search(r"HTTP (?:Error )?(\d{3})", str(exc))
        if code and code[1] == "404" and not listed:
            raise ValueError("GitHub shows no such public pull request, and the repository is not in IRIS_MCP_REPOS") from None
        reason = f"GitHub answered {code[1]}" if code else type(exc).__name__
        raise ValueError(f"Iris cannot read the pull request: {reason}") from None
    pull.body = body
    _OPEN.pop(key, None)
    _OPEN[key] = pull
    while len(_OPEN) > MAX_OPEN:
        del _OPEN[next(iter(_OPEN))]
    return pull


def current(arguments: dict[str, Any]) -> Pull:
    """Return the PR that `refresh` opened. Its commit does not move while the host reads the parts."""
    pull = _OPEN.get(_key(arguments))
    if pull is None:
        raise ValueError("Call preflight_pr first, with this repo and number")
    if arguments.get("head_sha") and arguments["head_sha"] != pull.head:
        raise ValueError(f"The parts are from commit {pull.head}. Call preflight_pr again to read another commit")
    return pull


def read_part(arguments: dict[str, Any]) -> dict[str, Any]:
    pull, part = current(arguments), _whole(arguments.get("part"))
    if not 1 <= part <= len(pull.parts):
        raise ValueError(f"part is a number from 1 to {len(pull.parts)}")
    nonce = shield.new_nonce()
    source = shield.Provenance("github:diff", True, ref=f"{pull.repo}#{pull.number}")
    text = shield.fence(pull.parts[part - 1], nonce, provenance=source)
    pull.read.add(part)
    return {
        "head_sha": pull.head, "part": part, "parts": len(pull.parts), "unread": len(pull.parts) - len(pull.read),
        "rule": shield.fence_rule(nonce), "text": text,
    }


def _is_media(reader: repo_reader.RepoReader, change: repo_reader.Change) -> bool:
    if not all(name.lower().endswith(_MEDIA) for name in change.paths):
        return False
    start = reader.first_bytes(change.paths[-1])
    if start is None:  # deleted, or a name that is not UTF-8: the reader does not know such a file
        return "\ndeleted file mode " in change.block
    # MP4, MOV and AVIF have their type after a length of four bytes.
    return start.startswith(_MEDIA_START) or start[4:8] == b"ftyp"


def _names(block: str) -> set[str | None]:
    """The names that Stage 0 reads in a block. For an odd name, for example `a b/c`, it is not the real name."""
    return {git_path(line) for line in block.split("\n") if line.startswith("diff --git ")}


def _plan(pull: Pull) -> None:
    """Sort the changed files into parts, gaps and media."""
    changes = pull.reader.changes(pull.base)
    pull.diff, pull.file_count = "".join(change.block for change in changes), len(changes)
    shown, withheld, binary, long, evidence, secret = [], [], [], [], [], set()
    for change in changes:
        path = change.paths[-1]
        if any(map(secrets.is_secret_path, change.paths)):
            withheld.append(path)
            secret.update(_names(change.block))
            continue
        evidence.append(change.block)
        pull.named.update(_names(change.block))
        if "\nBinary files " in change.block and "\n@@ -" not in change.block:
            if _is_media(pull.reader, change):
                pull.media += 1
            else:
                binary.append(path)
        elif len(change.block.partition("\n@@ -")[0]) > PART_CHARS // 2:
            long.append(path)
        else:
            shown.append(change)
    pull.evidence = "".join(evidence)
    pull.named -= secret
    for paths, reason in (
        (withheld, "not handed out, because the name is typical for secrets"),
        (binary, "binary, so there is no text to read"),
        (long, "the name is too long"),
    ):
        if paths:
            more = f" and {len(paths) - 5} more" if len(paths) > 5 else ""
            pull.gaps.append(f"{shield.disarm_title(', '.join(name[:200] for name in paths[:5]))}{more}: {reason}")
    # Code first. The order changes nothing about what must be read.
    shown.sort(key=lambda c: 3 if (r := path_rank(c.paths[-1])) == 1 and c.paths[-1].lower().endswith(_DATA) else r)
    current_part = ""
    for change in shown:
        for piece in _split_file(change.block, PART_CHARS):
            if current_part and len(current_part) + len(piece) > PART_CHARS:
                pull.parts.append(current_part)
                current_part = ""
            current_part += piece
    if current_part:
        pull.parts.append(current_part)


def _split_file(block: str, limit: int) -> list[str]:
    """Cut the diff of one file into pieces. Each piece has the file header and true line numbers."""
    if len(block) <= limit:
        return [block]
    header, *hunks = re.split(r"(?m)^(?=@@ -\d)", block)
    pieces, piece = [], header
    for hunk in hunks:
        for chunk in _split_hunk(hunk, limit - len(header)):
            if piece != header and len(piece) + len(chunk) > limit:
                pieces.append(piece)
                piece = header
            piece += chunk
    return [*pieces, piece]


def _split_hunk(hunk: str, room: int) -> list[str]:
    """Cut a hunk between lines. Cut inside a line only when the line alone is too long."""
    if len(hunk) <= room:
        return [hunk]
    first, *rows = hunk.removesuffix("\n").split("\n")
    old, new = map(int, re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", first).groups())
    room -= 100  # the line `@@` of each chunk
    width = room - len(CUT) - 2
    chunks, taken, size = [], [], 0
    start, counts = (old, new), [0, 0]

    def flush() -> None:
        nonlocal taken, size, start, counts
        if taken:
            chunks.append(f"@@ -{start[0]},{counts[0]} +{start[1]},{counts[1]} @@\n" + "\n".join(taken) + "\n")
        taken, size, start, counts = [], 0, (old, new), [0, 0]

    for row in rows:
        sign, text = row[:1], row[1:]
        cuts = [text[at:at + width] for at in range(0, len(text), width)] or [""]
        for index, cut in enumerate(cuts):
            last = index == len(cuts) - 1
            line = f"{sign}{cut}" + ("" if last else CUT)
            if size + len(line) + 1 > room or (len(cuts) > 1 and taken):
                flush()
            taken.append(line)
            size += len(line) + 1
            counts = [counts[0] + (sign in " -"), counts[1] + (sign in " +")]
            if last:
                old, new = old + (sign in " -"), new + (sign in " +")
    flush()
    return chunks
