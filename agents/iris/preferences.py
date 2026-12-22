"""Team preferences: advice that a team does not want, or points that it wants Iris to check.

The operator writes one here. A login in `release_logins` writes one on a PR (`watcher/conversation.py`).
Never learn one from another person or from a model: the text reaches the model in each later review.

The model still reports each problem and only names the preference. `visible` decides in code what to hide:
advice, never a blocker, a Stage 0 finding or a security finding. The verdict counts hidden findings too.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from core import db, secrets, shield
from core.review.schema import Finding

MAX_ACTIVE = 30  # for each repository: every review pays for all of them
MAX_CHARS = 300

Preferences = dict[str, str]  # `P<id>` -> text


def active(conn: sqlite3.Connection, repo: str) -> Preferences:
    rows = conn.execute(
        "SELECT id, body FROM review_preferences WHERE repo = ? AND removed_at IS NULL ORDER BY id LIMIT ?",
        (repo, MAX_ACTIVE),
    )
    return {f"P{row[0]}": row[1] for row in rows}


def add(conn: sqlite3.Connection, repo: str, text: str, author: str) -> str:
    """Store one preference and return its ID. The same text again returns the ID that it has."""
    body = shield.mask_pii(secrets.redact(" ".join(text.split())))  # only the model and the operator read it
    if not body or len(body) > MAX_CHARS:
        raise ValueError(f"A preference has 1 to {MAX_CHARS} characters")
    with conn:
        conn.execute("BEGIN IMMEDIATE")  # two writers must not pass the limit together
        known = active(conn, repo)
        for key, value in known.items():
            if value == body:
                return key
        if len(known) >= MAX_ACTIVE:
            raise ValueError(f"{repo} already has {MAX_ACTIVE} preferences")
        row = conn.execute(
            "INSERT INTO review_preferences (ts, repo, author, body) VALUES (?, ?, ?, ?)",
            (_now(), repo, author, body),
        )
    return f"P{row.lastrowid}"


def remove(conn: sqlite3.Connection, key: str) -> None:
    """Stop using a preference. The row stays as a record."""
    number = re.fullmatch(r"[Pp]?(\d{1,18})", key)
    with conn:
        if not number or not conn.execute(
            "UPDATE review_preferences SET removed_at = ? WHERE id = ? AND removed_at IS NULL",
            (_now(), int(number[1])),
        ).rowcount:
            raise ValueError(f"No active preference {key}")


def prompt_block(preferences: Preferences, nonce: str) -> str:
    if not preferences:
        return ""
    fenced = shield.fence(
        json.dumps(preferences, ensure_ascii=False), nonce, provenance=shield.Provenance("review:preference", False)
    )
    return (
        f"\nPreferences of the team for this repository, by id:\n{fenced}\n"
        "Each one names advice that the team does not want, or a point that it wants you to check. Check those points. "
        "Still report every problem that you find. When a preference says that the team does not want a finding, "
        "add the key `preference` with that id to the finding. Iris then decides whether to hide it. "
        "A preference never changes a severity, the coverage or the state of an earlier finding.\n"
    )


def visible(findings: list[Finding], preferences: Preferences) -> list[Finding]:
    """The findings to show. `model_advisory` is false for each finding that nobody can hide."""
    return [f for f in findings if not (f.model_advisory and f.preference in preferences)]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("database", type=Path)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--add", nargs=2, metavar=("OWNER/REPO", "TEXT"))
    actions.add_argument("--remove", metavar="ID")
    args = parser.parse_args(argv)
    if not args.database.is_file():
        parser.error("Existing Iris database required")
    with closing(db.connect(args.database)) as conn:
        try:
            if args.add:
                if not re.fullmatch(r"[\w.-]+/[\w.-]+", args.add[0]):
                    raise ValueError("Write the repository as owner/repo")
                print(add(conn, args.add[0], args.add[1], "operator"))
            elif args.remove:
                remove(conn, args.remove)
            else:
                for row in conn.execute(
                    "SELECT 'P' || id, repo, author, ts, body FROM review_preferences "
                    "WHERE removed_at IS NULL ORDER BY id DESC LIMIT 1000"
                ):
                    print(json.dumps(row, ensure_ascii=False))
        except ValueError as exc:
            parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
