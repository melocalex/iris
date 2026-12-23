"""The private chat of the service: Telegram, by long polling, for the people in `operator_ids` only.

Python decides who gets an answer, from the IDs that Telegram gives. Groups, strangers and buttons get none.
The model can read watched repositories and ask for one more review. It has no other tool.
A tool gives little text, because each result goes back to the model and costs tokens.
"""
from __future__ import annotations

import logging
from contextlib import closing, suppress
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from core import db, secrets, shield
from core.github_app import is_repo_name
from core.memory import Memory
from core.tools.registry import ToolRegistry, ToolSpec
from core.transports.router import Conversation, RouterContext, handle_incoming_event
from core.transports.telegram import TelegramAdapter

from .agent import build_iris
from .watcher.conversation import MAX_ROUNDS_PER_HEAD, load_requests

log = logging.getLogger("iris.chat")

TOOLS = frozenset({
    "list_repos", "list_prs", "get_pr", "get_pr_diff", "get_checks", "get_pr_reviews", "request_review",
})
POLL_S = 10  # less than the time that the service has to stop
RETRY_S = 30.0  # after an error of Telegram
MAX_UNKNOWN = 20  # IDs in the log while nobody is the owner
MAX_ROWS = 50
MAX_BODY_CHARS = 4_000
MAX_DIFF_CHARS = 20_000

FAILED = "I could not answer that. The log of the service has the reason. Send it again in a moment."
WELCOME = "New conversation. Ask me about your pull requests, my reviews, or a review of the same commit again."
SECRET_FILE = "(The name of this file is typical for secrets, so its text is not shown.)"
RULES = """

# This chat
- You talk with your owner in a private chat on Telegram. Write short, plain text without Markdown.
- You review pull requests in the background, by yourself. The result goes to the pull request.
- Before you talk about a review, read it with `get_pr_reviews`. Before you talk about code, read the code.
- `request_review` asks for one more review of the current commit. It gives no result here, so say that it started.
- When a tool answers `pending_approval`, nothing happened yet. The next message tells the owner how to confirm.
- Here you cannot comment, approve, merge, or change code or settings. Say so when the owner asks for it.
"""


def _tools(cfg: Any, path: str | Path, github: Any, wake: Callable[[], None]) -> ToolRegistry:
    def names() -> list[str]:
        if cfg.watched_repos:
            return list(cfg.watched_repos)
        installed = github.list_installed_repos()
        found = (r["full_name"] for r in installed if not r["archived"] and not r["disabled"])
        return list(dict.fromkeys(filter(is_repo_name, found)))

    def find(repo: Any) -> str:
        """The model names the repository, and the App token can read others. Take the name from the list."""
        for name in names():
            if name.lower() == str(repo).lower():
                return name
        raise ValueError(f"{str(repo)[:100]!r} is not a repository that Iris watches")

    def list_repos() -> dict[str, Any]:
        found = names()
        return {"count": len(found), "repos": found[:200]}

    def list_prs(repo: str) -> dict[str, Any]:
        found = github.list_open_prs(repo)
        return {"count": len(found), "open": [
            {"number": p["number"], "title": p["title"][:200], "author": p["user"]["login"], "draft": bool(p.get("draft"))}
            for p in found[:MAX_ROWS]
        ]}

    def get_pr(repo: str, number: int) -> dict[str, Any]:
        pr = github.get_pr(repo, number)
        fields = ("number", "title", "state", "draft", "changed_files", "additions", "deletions", "html_url")
        return {
            **{key: pr.get(key) for key in fields}, "author": pr["user"]["login"], "commit": pr["head"]["sha"],
            "branch": pr["head"].get("ref"), "base": pr["base"].get("ref"),
            "body": shield.mask_pii(pr.get("body") or "")[:MAX_BODY_CHARS],
        }

    def get_pr_diff(repo: str, number: int, path: str = "") -> dict[str, Any]:
        files = github.get_pr_files(repo, number)
        chosen = [file for file in files if not path or file["filename"] == path]
        if not chosen:
            raise ValueError(f"{path[:200]!r} is not a file of this pull request")
        shown, missing, room = [], [], MAX_DIFF_CHARS
        for file in chosen:
            if any(secrets.is_secret_path(file.get(key) or "") for key in ("filename", "previous_filename")):
                text = SECRET_FILE
            else:
                text = file.get("patch") or "(GitHub gives no text for this file.)"
            if room <= 0:
                missing.append(file["filename"])
                continue
            cut = len(text) > room
            shown.append({"path": file["filename"], "patch": text[:room] + ("\n(cut here)" if cut else "")})
            room -= len(text)
        return {"files": len(files), "shown": shown, "not_shown": missing[:MAX_ROWS], "not_shown_count": len(missing)}

    def get_checks(repo: str, number: int) -> list[dict[str, Any]]:
        checks = github.get_checks(repo, github.get_pr(repo, number)["head"]["sha"])
        return [{key: c.get(key) for key in ("name", "status", "conclusion")} for c in checks[:MAX_ROWS]]

    def get_pr_reviews(repo: str, number: int) -> dict[str, Any]:
        with closing(db.connect(path)) as conn:
            return Memory(conn).pr_reviews(repo, number)

    def request_review(repo: str, number: int) -> dict[str, Any]:
        pr = github.get_pr(repo, number)
        sha = pr["head"]["sha"]
        if pr["state"] != "open" or (pr.get("draft") and not cfg.review_drafts):
            raise ValueError("The pull request is closed or a draft, so Iris does not review it")
        with closing(db.connect(path)) as conn:
            mem = Memory(conn)
            if any(r["commit"] == sha for r in mem.pr_reviews(repo, number)["reviews"]):
                if len(load_requests(conn, repo).get((number, sha), [])) >= MAX_ROUNDS_PER_HEAD:
                    raise ValueError(f"This commit already had {MAX_ROUNDS_PER_HEAD} more reviews. Push a new commit")
                mem.event("review_request", {
                    "repo": repo, "pr_number": number, "head_sha": sha, "comment_ids": [], "replies": [],
                }, actor="owner", source_type="chat")
                note = "One more review of this commit is on its way."
            else:
                note = "The first review of this commit is not finished. It needs no request."
        wake()
        return {"commit": sha[:7], "note": note}

    text, whole = {"type": "string"}, {"type": "integer"}
    registry = ToolRegistry()

    def add(name: str, description: str, fn: Callable[..., Any], *, number: bool = True, **more: Any) -> None:
        def call(repo: str, **rest: Any) -> Any:
            if number:
                rest["number"] = int(rest["number"])
            return fn(find(repo), **rest)

        needed = {"repo": text, **({"number": whole} if number else {})}
        write = more.pop("write", False)
        registry.register(ToolSpec(
            name=name, description=description, fn=call, group="chat",
            tool_class=shield.WRITE if write else shield.READ, risk="write" if write else "none",
            parameters={"type": "object", "properties": {**needed, **more}, "required": list(needed)},
        ))

    registry.register(ToolSpec(
        name="list_repos", description="List the repositories that you watch.", tool_class=shield.READ,
        fn=list_repos, group="chat", parameters={"type": "object", "properties": {}},
    ))
    add("list_prs", "List the open pull requests of a repository.", list_prs, number=False)
    add("get_pr", "Read the title, the text and the size of a pull request.", get_pr)
    add("get_pr_diff", "Read the change. With `path`, read one file. A large change is cut.", get_pr_diff, path=text)
    add("get_checks", "Read the CI results of the current commit of a pull request.", get_checks)
    add("get_pr_reviews", "Read your own last reviews of a pull request and the open findings.", get_pr_reviews)
    add("request_review", "Ask for one more review of the current commit. It costs money.", request_review, write=True)
    return registry


def start(sup: Any, cfg: Any, path: str | Path, github: Any, adapter: Any) -> None:
    """Add the chat to the service. The token stays out of each error, because the URL of Telegram holds it."""
    transport = TelegramAdapter(secrets.get_secret("TELEGRAM_BOT_TOKEN", required=True))
    contract = Path(__file__).with_name("contract.md").read_text(encoding="utf-8") + RULES
    agent = replace(build_iris(cfg.voice), contract=contract, tools=TOOLS)
    registry = _tools(cfg, path, github, lambda: sup.wake("watcher"))
    owners = {person for person in cfg.operator_ids if person.isdecimal()}  # Telegram has numbers only
    unknown: set[str] = set()
    talks: dict[str, Conversation] = {}
    if not owners:
        log.warning("The chat has no owner, so it answers nobody. Write to the bot, then look here for your ID.")

    def reason(exc: Exception) -> str:
        return f"{type(exc).__name__}: {secrets.redact(str(exc).replace(transport.bot_token, '***'))[:300]}"

    def ask_telegram(offset: int, on_event: Callable[[Any], Any], wait_s: int) -> int:
        try:
            return transport.poll_once(offset, on_event, poll_timeout_s=wait_s)
        except Exception as exc:
            sup.stop_event.wait(RETRY_S)
            raise RuntimeError(f"Telegram gave no messages: {reason(exc)}") from None

    def answer(event: Any, mem: Memory) -> None:
        if event.text.strip().lower() in ("/start", "/new"):
            talks.pop(event.sender_id, None)
            transport.send_text(event.channel_id, WELCOME)
            return
        handle_incoming_event(event, RouterContext(
            agent=agent, cfg=cfg, adapter=adapter, transport=transport, registry=registry, mem=mem,
            conversation=talks.setdefault(event.sender_id, Conversation()),
        ))

    def poll() -> None:
        events: list[Any] = []
        following = ask_telegram(0, events.append, POLL_S)
        if following:
            # Telegram forgets these messages before Iris acts on them. So a crash never runs one twice.
            ask_telegram(following, lambda _: None, 0)
        for event in events:
            if not event.is_dm or event.metadata.get("kind") == "callback":
                continue
            if event.sender_id not in owners:
                if not owners and event.sender_id not in unknown and len(unknown) < MAX_UNKNOWN:
                    unknown.add(event.sender_id)
                    log.warning(
                        "The Telegram account %s wrote to the bot. Iris did not check who it is. "
                        "Only if it is yours, put this ID into operator_ids.", event.sender_id,
                    )
                continue
            try:
                with closing(db.connect(path)) as conn:
                    answer(event, Memory(conn))
            except Exception as exc:
                log.warning("The chat could not answer: %s", reason(exc))
                with suppress(Exception):  # the log has the first error
                    transport.send_text(event.channel_id, FAILED)

    sup.add_periodic("chat", 1, poll)
