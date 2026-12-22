"""Feedback on model advice. A trusted person decides: the operator here, or a login in `release_logins` that
answers a finding on the PR (`watcher/conversation.py`). Never learn a decision from the PR author or a model.
"""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path

from core import db
from core.review.diff import parse_patches


def apply_feedback(conn, repo, review, diff, pr_number=None):
    """Hide repeats for display only. Keep the original gate and full audit record.

    On the PR of the decision, a repeat is advice of the same category about the same quoted line: a model
    seldom uses the same words twice. The line must be the only one with that text among the added lines of the
    file, and a dismissed `suggestion` does not hide a `fix`.
    Everywhere else the claim and the lines around it must be equal too.
    """
    patches = parse_patches(diff)
    fingerprints, wanted = {}, []
    for index, finding in enumerate(review.findings):
        patch = patches.get(finding.path)
        if (
            finding.model_advisory
            and finding.claim
            and patch
            and finding.line in patch.added
            and patch.lines[finding.line].strip()
        ):
            context = [patch.lines.get(n) for n in range(finding.line - 2, finding.line + 3)]
            key = json.dumps([repo, finding.path, finding.category, finding.severity, finding.claim, context])
            digest = hashlib.sha256(key.encode()).hexdigest()
            fingerprints[id(finding)] = digest
            text = patch.lines[finding.line].strip()
            unique = finding.evidence.strip() == text and [patch.lines[n].strip() for n in patch.added].count(text) == 1
            wanted.append(
                [index, digest, unique, finding.path, finding.category, finding.evidence, finding.severity]
            )
    dismissed = (
        "SELECT 1 FROM finding_feedback AS f JOIN review_findings AS r ON f.finding_id=r.id "
        "WHERE r.repo=:repo AND r.status='false_positive' AND f.expires_at > datetime('now') "
    )
    rows = conn.execute(
        "SELECT json_extract(p.value,'$[0]') FROM json_each(:wanted) AS p WHERE "
        f"EXISTS ({dismissed} AND f.digest=json_extract(p.value,'$[1]')) OR json_extract(p.value,'$[2]') AND "
        f"EXISTS ({dismissed} AND r.pr_number=:pr AND r.path=json_extract(p.value,'$[3]') "
        "AND r.category=json_extract(p.value,'$[4]') AND r.evidence=json_extract(p.value,'$[5]') "
        "AND r.severity IN (json_extract(p.value,'$[6]'), 'fix'))",
        {"wanted": json.dumps(wanted), "repo": repo, "pr": pr_number},
    )
    hidden = {row[0] for row in rows}
    return [f for index, f in enumerate(review.findings) if index not in hidden], fingerprints


def find_at(conn, repo, places):
    """Map each place (PR number, commit, path, line) to its finding, when that finding can receive feedback.

    Any second finding at the place makes it ambiguous, also a withdrawn one: its comment is still on the PR.
    A hidden finding has no comment, so it does not count.
    """
    rows = conn.execute(
        "SELECT r.pr_number, r.head_sha, r.path, r.line, MAX(f.finding_id) FROM json_each(?) AS p "
        "JOIN review_findings AS r ON r.repo=? AND r.pr_number=json_extract(p.value,'$[0]') "
        "AND r.head_sha=json_extract(p.value,'$[1]') AND r.path=json_extract(p.value,'$[2]') "
        "AND r.line=json_extract(p.value,'$[3]') AND NOT r.hidden LEFT JOIN finding_feedback AS f ON f.finding_id=r.id "
        "GROUP BY r.pr_number, r.head_sha, r.path, r.line "
        "HAVING COUNT(f.finding_id)=1 AND COUNT(*)=1 AND MAX(r.status) IN ('open','false_positive')",
        (json.dumps(list(places)), repo),
    )
    return {tuple(place): finding for *place, finding in rows}


def decide(conn, finding_id, restore=False):
    with conn:
        row = conn.execute("SELECT digest FROM finding_feedback WHERE finding_id=?", (finding_id,)).fetchone()
        if not row:
            raise ValueError("Only eligible model advisories with changed-line context can receive feedback")
        if restore:
            conn.execute("UPDATE finding_feedback SET expires_at=NULL WHERE digest=?", row)
            conn.execute(
                "UPDATE review_findings SET status='open' WHERE status='false_positive' AND id IN "
                "(SELECT finding_id FROM finding_feedback WHERE digest=?)",
                row,
            )
        else:
            if not conn.execute(
                "UPDATE review_findings SET status='false_positive' WHERE id=? AND status='open'",
                (finding_id,),
            ).rowcount:
                raise ValueError("Finding must be open")
            conn.execute(
                "UPDATE finding_feedback SET expires_at=datetime('now','+30 days') WHERE finding_id=?",
                (finding_id,),
            )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--false-positive", type=int)
    actions.add_argument("--restore", type=int)
    args = parser.parse_args(argv)
    if not args.database.is_file():
        parser.error("Existing Iris database required")
    with closing(db.connect(args.database)) as conn:
        if args.false_positive is not None or args.restore is not None:
            restore = args.restore is not None
            decide(conn, args.restore if restore else args.false_positive, restore)
        else:
            for row in conn.execute(
                "SELECT r.id,r.repo,r.pr_number,r.path,r.line,r.claim,r.status,f.expires_at "
                "FROM finding_feedback f JOIN review_findings r ON r.id=f.finding_id ORDER BY r.id DESC LIMIT 100"
            ):
                print(json.dumps(row))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
