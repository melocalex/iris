"""Let the native reviewer read the repository at the PR head before it answers.

The model gets three read-only tools. Repository and commit are fixed here, in code: a tool call carries
only a path or a text, so text in a pull request cannot point the reviewer at another repository.
"""
from __future__ import annotations

from typing import Any, Callable

from core import engine, secrets, shield
from core.llm_adapters import ModelAdapter
from core.repo_reader import RepoReader
from core.tools.registry import ToolRegistry, ToolSpec

MAX_CONTEXT_CHARS = 160_000  # all tool results of one review call
MAX_ANSWER_TOKENS = 8192
REVIEW_TOOLS = frozenset({"get_file", "list_dir", "search_code"})

_HOW_TO_READ = """
## Repository access
The diff shows only the changed lines. Use the tools to read the repository at the PR head commit.
- Before you report a finding, read the code that can prove it wrong.
- For a changed function, type, route, event, or column, search for its callers and consumers.
- For a deleted guard, search for another guard on the same path.
- Set `path`, `line`, and `evidence` to the changed line. Cite the other location in `mechanism`.
- A search without a match is evidence only for the exact text that you searched for.
"""

_ANSWER_NOW = (
    "No more reads are available. Answer now with only the review JSON. If you still need a file to decide, "
    "name it in `coverage_notes` and set `coverage` to partial."
)


class RepoTools:
    """The read tools of one review. The repository opens on the first call."""

    def __init__(self, open_repo: Callable[[], RepoReader]) -> None:
        self._open = open_repo
        self._reader: RepoReader | None = None
        self._used = 0
        self.unavailable = False

    def _read(self, action: Callable[[RepoReader], str]) -> str:
        if self.unavailable:
            raise RuntimeError("Repository files are not available for this review")
        if self._used >= MAX_CONTEXT_CHARS:
            raise RuntimeError("Read limit reached for this review: answer with what you have")
        if self._reader is None:
            try:
                self._reader = self._open()
            except Exception:
                self.unavailable = True
                raise RuntimeError("Repository files are not available for this review") from None
        out = secrets.redact(action(self._reader))
        self._used += len(out)
        return out

    def registry(self) -> ToolRegistry:
        text = {"type": "string"}
        number = {"type": "integer"}
        registry = ToolRegistry()
        for name, description, fn, properties, required in (
            (
                "get_file",
                "Read numbered lines of one file at the PR head (400 lines at most per call).",
                lambda path, start_line=1, end_line=None: self._read(
                    lambda repo: repo.read(path, start_line, end_line)
                ),
                {"path": text, "start_line": number, "end_line": number},
                ["path"],
            ),
            (
                "list_dir",
                "List one directory at the PR head. Leave path empty for the root.",
                lambda path="": self._read(lambda repo: repo.list_dir(path)),
                {"path": text},
                [],
            ),
            (
                "search_code",
                "Find an exact text (case-sensitive, not a pattern) in the repository at the PR head.",
                lambda text, path="": self._read(lambda repo: repo.search(text, path)),
                {"text": text, "path": text},
                ["text"],
            ),
        ):
            registry.register(
                ToolSpec(
                    name=name,
                    description=description,
                    tool_class=shield.READ,
                    fn=fn,
                    group="review",
                    parameters={"type": "object", "properties": properties, "required": required},
                )
            )
        return registry


def answer_with_repo(adapter: ModelAdapter, ctx: Any, *, max_steps: int) -> tuple[str, list[str]]:
    """Run the read loop for one `ReviewContext`. Return the raw answer and the coverage gaps."""
    tools = RepoTools(ctx.open_repo)
    text = engine.run_turn(
        adapter,
        system_prompt=f"{ctx.reviewer_prompt}\n{_HOW_TO_READ}",
        user_message=ctx.prompt,
        turn=engine.TurnState(
            person_id="watcher",
            channel_id=f"{ctx.repo}#{ctx.pr_number}",
            origin="watch",
            nonce=ctx.nonce,
            tainted_external=True,  # the prompt already holds the PR body and diff
        ),
        registry=tools.registry(),
        allowed_tools=REVIEW_TOOLS,
        policy=shield.ShieldPolicy(),
        mem=None,  # the metered adapter records the usage of every call
        max_steps=max_steps,
        max_tokens=MAX_ANSWER_TOKENS,
        final_instruction=_ANSWER_NOW,
    )
    gaps = ["The reviewer asked for repository files, but they were not available."] if tools.unavailable else []
    return text, gaps
