"""Local operator feedback. Never learn suppression decisions from PR or model text."""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path

from core import db
from core.review.diff import parse_patches


def apply_feedback(conn, repo, review, diff):
    """Hide exact repeats for display only. Keep the original gate and full audit record."""
    patches = parse_patches(diff)
    visible, fingerprints = [], {}
    for finding in review.findings:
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
            if conn.execute(
                "SELECT 1 FROM finding_feedback AS f JOIN review_findings AS r ON f.finding_id=r.id "
                "WHERE f.digest=? AND r.repo=? AND r.status='false_positive' AND f.expires_at > datetime('now') LIMIT 1",
                (digest, repo),
            ).fetchone():
                continue
        visible.append(finding)
    return visible, fingerprints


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
