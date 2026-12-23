"""Run external linters on the changed files and turn their results into Stage 0 alerts.

The PR author controls the files, so:
- A linter reads a new directory that holds only the changed files of its own types. The linter settings
  of the PR are not there: `biome.json` or `.gitleaksignore` could switch the linter off.
- A linter does not start in the directory of these files, so an interpreter does not load a module that the PR
  added.
- A linter gets no secrets and an empty home directory, and has a time limit and an output limit.
- Only problems on lines that the PR added count. Old problems in the same file are not about this PR.
- A linter that the operator selected and that did not finish is a coverage gap, never a clean result.
"""
from __future__ import annotations

import json
import os.path
import re
import shutil
import tempfile
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator, NamedTuple
from urllib.parse import unquote

from core import secrets, shield
from core.process import bounded_output
from core.review.diff import Patch
from core.review_config import LinterConfig

MAX_FILES = 300
MAX_ALERTS = 20  # for each linter
MAX_MESSAGE_CHARS = 300
MAX_OUTPUT_BYTES = 5_000_000
MAX_LINES = 1_000_000
TIMEOUT_S = 60
# Some tools count these as line breaks and git does not, so the line numbers would not match.
_OTHER_LINE_BREAK = re.compile("\r(?!\n)|[\x85\u2028\u2029]")
_SCRIPTS = ("*.js", "*.jsx", "*.mjs", "*.cjs", "*.ts", "*.tsx", "*.mts", "*.cts")
_CODE = (
    *_SCRIPTS, "*.py", "*.go", "*.java", "*.kt", "*.kts", "*.scala", "*.rb", "*.php", "*.cs", "*.rs", "*.swift",
    "*.c", "*.h", "*.cc", "*.cpp", "*.hpp", "*.sh", "*.bash",
)
_DOCKERFILES = ("Dockerfile", "Dockerfile.*", "*.dockerfile", "*.Dockerfile", "Containerfile")
CONFIG = "{config}"  # in a command: the path of the settings that the operator wrote


class Problem(NamedTuple):
    path: str
    line: int
    level: str  # error | warning | anything else is minor
    rule: str
    message: str


def parse_sarif(report: Any) -> Iterator[Problem]:
    """Results of a SARIF 2.1.0 report. Most linters and scanners can write this format."""
    for run in report["runs"]:
        for call in run.get("invocations") or []:
            notes = (call.get("toolExecutionNotifications") or []) + (call.get("toolConfigurationNotifications") or [])
            if call.get("executionSuccessful") is False or any(n.get("level") == "error" for n in notes):
                raise ValueError("the tool reports an error")
        rules = {r.get("id"): r for r in run["tool"]["driver"].get("rules") or []}
        for result in run.get("results") or []:
            if result.get("suppressions"):
                continue
            rule = str(result.get("ruleId") or "")
            default = (rules.get(rule, {}).get("defaultConfiguration") or {}).get("level")
            place = result["locations"][0]["physicalLocation"]
            yield Problem(
                str(place["artifactLocation"]["uri"]),
                int((place.get("region") or {}).get("startLine") or 0),
                str(result.get("level") or default or "warning"),
                rule,
                str(result["message"].get("text") or ""),
            )


def parse_shellcheck(report: Any) -> Iterator[Problem]:
    for c in report["comments"]:
        yield Problem(c["file"], c["line"], c["level"], f"SC{c['code']}", c["message"])


def parse_actionlint(report: Any) -> Iterator[Problem]:
    for e in report:
        yield Problem(e["filepath"], e["line"], "error", e["kind"], e["message"])


def parse_semgrep(report: Any) -> Iterator[Problem]:
    """Not SARIF: there, a `nosem` comment marks a result as suppressed, also with `--disable-nosem`."""
    for e in report["errors"]:
        if not e.get("path"):
            raise ValueError("the tool reports an error")
        yield Problem(e["path"], 0, "error", "unchecked", str(e.get("message") or ""))
    for r in report["results"]:
        minor = r["extra"]["severity"].upper() in ("INFO", "LOW", "INVENTORY", "EXPERIMENT")
        # The ID starts with the directories of the rules file. A review can be public.
        rule = r["check_id"].rsplit(".", 1)[-1]
        yield Problem(r["path"], r["start"]["line"], "note" if minor else "error", rule, r["extra"]["message"])


def parse_eslint(report: Any) -> Iterator[Problem]:
    for file in report:
        for m in file["messages"]:
            # ESLint also exits with 0 for a file that it ignored. That message has no line.
            unchecked = m.get("fatal") or "line" not in m
            rule = "unchecked" if unchecked else m["ruleId"] or "directive"
            # The operator chose `warn` for this rule, so it must not get a severity that blocks a PR.
            level = "error" if m["severity"] == 2 else "note"
            yield Problem(file["filePath"], m.get("line", 0), level, rule, m["message"])


@dataclass(frozen=True)
class Tool:
    command: tuple[str, ...]
    files: tuple[str, ...]
    parse: Callable[[Any], Iterator[Problem]] = parse_sarif
    category: str = "pattern"
    scan_directory: bool = False  # True when the last argument is one directory and not the files
    diff_only: bool = False  # True when the added lines are enough. GitHub does not serve large files.
    unparsed: str = ""  # start of `rule: message` when the tool gave up on a file (regular expression)
    settings: tuple[str, ...] = ()  # files that `files` matches, but that can change what the tool does
    start_above: bool = False  # True when the tool reads only files below the directory where it starts
    skip: str = ""  # end of the names that `files` matches, but that are not for this tool
    by_name: bool = False  # True when `files` matches the file name only. In a path, `*` also matches `/`.

    def reads(self, path: str) -> bool:
        path = PurePosixPath(path).name if self.by_name else path
        return any(fnmatchcase(path, p) for p in self.files) and not (self.skip and path.endswith(self.skip))


TOOLS = {
    "shellcheck": Tool(
        ("shellcheck", "--norc", "-f", "json1"), ("*.sh", "*.bash"), parse_shellcheck,
        unparsed=r"SC10(7[0-3]|88|89):",  # another shell, or a syntax error
    ),
    "actionlint": Tool(
        ("actionlint", "-no-color", "-shellcheck=", "-pyflakes=", "-format", "{{json .}}"),
        (".github/workflows/*.yml", ".github/workflows/*.yaml"),
        parse_actionlint,
        unparsed="syntax-check: could not parse",
    ),
    "biome": Tool(("biome", "lint", "--reporter=sarif", "--max-diagnostics=none"), _SCRIPTS, unparsed="parse:"),
    "gitleaks": Tool(
        (
            "gitleaks", "dir", "--no-banner", "--redact=100", "--ignore-gitleaks-allow", "--exit-code", "0",
            "--report-format", "sarif", "--report-path", "-",
        ),
        ("*",), category="security", scan_directory=True, diff_only=True,
        settings=(".gitleaks.toml", ".gitleaksignore"),
    ),
    "ruff": Tool(
        (
            "ruff", "check", "--isolated", "--no-cache", "--output-format", "sarif",
            # Rules that find defects. Style depends on the settings of the project, and Iris does not read them.
            "--select", "E9,E722,F,B,PLE,ASYNC,W605", "--ignore", "B904,B905",
        ),
        ("*.py", "*.pyi"), unparsed="invalid-syntax:",
    ),
    "hadolint": Tool(
        ("hadolint", "--no-fail", "-f", "sarif"), _DOCKERFILES, unparsed="DL1000:", skip=".dockerignore",
        by_name=True,
    ),
    "semgrep": Tool(
        (
            "semgrep", "scan", "--json", "--quiet", "--metrics", "off", "--disable-version-check", "--disable-nosem",
            "--max-target-bytes", "0",  # semgrep skips a larger file and does not say so
            "--config", CONFIG,
        ),
        _CODE, parse_semgrep, category="security", unparsed="unchecked:",
    ),
    "eslint": Tool(
        ("eslint", "--format", "json", "--config", CONFIG),  # with `--config`, ESLint looks for no other settings
        ("*.js", "*.mjs", "*.cjs"), parse_eslint, unparsed="unchecked:", start_above=True,
    ),
}


def tool_for(linter: LinterConfig) -> Tool:
    if linter.command:
        return Tool(
            linter.command, linter.files, category=linter.category or "pattern",
            settings=("eslint.config.*", ".eslintrc.*"),
        )
    tool = TOOLS[linter.name]
    if linter.config:
        command = tuple(linter.config if part == CONFIG else part for part in tool.command)
        return replace(tool, command=command, files=linter.files or tool.files)
    return tool


def check_linters(linters: tuple[LinterConfig, ...]) -> None:
    """Fail at startup when a selected linter is unknown or not installed."""
    for linter in linters:
        if not linter.command and linter.name not in TOOLS:
            raise ValueError(f"Unknown linter {linter.name!r}: use {', '.join(TOOLS)}, or set `command` and `files`")
        wants_config = not linter.command and CONFIG in TOOLS[linter.name].command
        if wants_config != bool(linter.config):
            raise ValueError(f"Linter {linter.name!r} {'needs' if wants_config else 'does not use'} `config`")
        if linter.config and not (os.path.isabs(linter.config) and os.path.isfile(linter.config)):
            raise ValueError(f"Linter {linter.name!r}: `config` must be the full path of a file")
        program = tool_for(linter).command[0]
        if "/" in program and not program.startswith("/"):
            raise ValueError(f"Linter {linter.name!r}: write the full path of {program!r}")
        if shutil.which(program) is None:
            raise ValueError(f"Linter {linter.name!r} is not installed: {program!r} is not on PATH")


def _added_text(patch: Patch) -> str:
    """The added lines at their real line numbers, with empty lines for the rest of the file."""
    if max(patch.added) > MAX_LINES:
        raise ValueError("Too many lines")
    return "\n".join(patch.lines[n] if n in patch.added else "" for n in range(1, max(patch.added) + 1))


def _write(root: Path, path: str, text: str) -> None:
    parts = path.split("/")
    if not all(parts) or {".", ".."} & set(parts) or "\0" in path:
        raise ValueError("Unsafe path")
    target = root.joinpath(*parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as file:  # two names can be one file where the disk ignores case
        file.write(text.encode("utf-8"))


def _run(tool: Tool, base: Path, root: Path, files: dict[str, int]) -> tuple[list[Problem], set[str]]:
    """Run the tool on `files` (path and number of lines) below `root`.

    Returns the problems, and what the report says that is not about a line of these files.
    """
    empty = base / "empty"
    empty.mkdir()
    start = base if tool.start_above else empty
    raw, code = bounded_output(
        [*tool.command, *([str(root)] if tool.scan_directory else [f"{root}/{p}" for p in files])],
        env=secrets.scrubbed_env(extra={"HOME": str(empty)}), limit=MAX_OUTPUT_BYTES, timeout=TIMEOUT_S, cwd=start,
    )
    if len(raw) > MAX_OUTPUT_BYTES:
        raise ValueError("too much output")
    if code not in (0, 1):  # by convention 1 means that the linter found problems
        raise ValueError(f"exit code {code}")
    found: list[Problem] = []
    notes: set[str] = set()
    for problem in tool.parse(json.loads(raw)):
        # A SARIF path is a URI, but some tools do not encode it. A real `%69` in a name must not hide a result.
        names = {
            os.path.normpath(start / name.removeprefix("file://")).removeprefix(f"{root}/")
            for name in (problem.path, unquote(problem.path))
        } & set(files)
        if len(names) != 1:
            notes.add("a result names an unknown file")
            continue
        path = names.pop()
        if tool.unparsed and re.match(tool.unparsed, f"{problem.rule}: {problem.message}"):
            notes.add(f"could not check {path}")
        elif problem.line > files[path] or (problem.line < 1 and problem.level == "error"):
            notes.add(f"a result names an unknown line of {path}")
        found.append(problem._replace(path=path))
    return found, notes


def _alerts(linter: LinterConfig, tool: Tool, problems: list[Problem], patches: dict[str, Patch]) -> list[dict]:
    alerts: dict[tuple[str, int, str], dict[str, Any]] = {}
    for p in problems:
        if p.line not in patches[p.path].added:
            continue
        text = shield.disarm_title(" ".join(secrets.redact(f"{linter.name} {p.rule}: {p.message}").split()))
        alerts.setdefault((p.path, p.line, p.rule), {
            "severity": linter.severity if p.level in ("error", "warning") else "suggestion",
            "category": tool.category,
            "path": p.path,
            "file_line": p.line,
            "linter": linter.name,
            "message": text[:MAX_MESSAGE_CHARS],
        })
    rank = ("blocker", "fix", "suggestion")
    ordered = sorted(alerts.values(), key=lambda a: (rank.index(a["severity"]), a["path"], a["file_line"]))
    if len(ordered) > MAX_ALERTS:
        more = {
            "severity": ordered[MAX_ALERTS]["severity"],
            "category": tool.category,
            "path": None,
            "linter": linter.name,
            "message": f"{linter.name} found {len(ordered) - MAX_ALERTS} more problems on lines that this PR adds.",
        }
        ordered = [*ordered[:MAX_ALERTS], more]
    return ordered


def run_linters(
    linters: tuple[LinterConfig, ...],
    patches: dict[str, Patch],
    load_source: Callable[[str], str] | None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return the alerts and the coverage gaps of all selected linters."""
    if not linters:
        return [], []
    alerts: list[dict[str, Any]] = []
    gaps: list[str] = []
    changed = sorted(path for path, patch in patches.items() if patch.added)
    if len(changed) > MAX_FILES:
        gaps.append(f"Linters read only the first {MAX_FILES} of {len(changed)} changed files")
        changed = changed[:MAX_FILES]
    sources: dict[str, str | None] = {}

    def source(path: str) -> str | None:
        if path not in sources:
            try:
                if load_source is None:
                    raise ValueError("Missing source")
                sources[path] = load_source(path)
            except Exception:  # noqa: BLE001 - one unreadable file is a gap, not a failed review
                sources[path] = None
        return sources[path]

    for linter in linters:
        tool = tool_for(linter)
        with tempfile.TemporaryDirectory(prefix="iris-lint-") as directory:
            base = Path(directory).resolve()
            root, files = base / "files", {}
            for path in changed:
                if not tool.reads(path):
                    continue
                try:
                    if any(fnmatchcase(PurePosixPath(path).name.casefold(), name) for name in tool.settings):
                        raise ValueError("This file can change what the linter does")
                    text = _added_text(patches[path]) if tool.diff_only else source(path)
                    if text is None or (not tool.diff_only and _OTHER_LINE_BREAK.search(text)):
                        raise ValueError("No source, or lines that git counts in another way")
                    _write(root, path, text)
                    files[path] = text.count("\n") + 1
                except (ValueError, OSError):
                    gaps.append(shield.disarm_title(f"{linter.name} did not read {path}"))
            if not files:
                continue
            try:
                problems, notes = _run(tool, base, root, files)
                alerts.extend(_alerts(linter, tool, problems, patches))
                gaps.extend(shield.disarm_title(f"{linter.name}: {note}") for note in sorted(notes))
            except Exception as exc:  # noqa: BLE001 - a broken linter must not stop the review
                reason = str(exc) if type(exc) in (ValueError, TimeoutError) else type(exc).__name__
                gaps.append(f"{linter.name} did not finish ({reason})")
    return alerts, gaps
