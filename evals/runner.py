"""Offline benchmark runner for Iris's Stage 0 structural preflight eval suite.

Usage:
    python -m evals.runner
"""
from __future__ import annotations

import json
import sys
from typing import Any

from agents.iris.preflight import analyze_pr

from .cases import EVAL_CASES, EvalCase


def _verdict_from_alerts(alerts: list[dict[str, Any]]) -> str:
    if any(a.get("severity") == "blocker" for a in alerts):
        return "blocker"
    if alerts:
        return "nonblocking"
    return "clean"


def run_eval_case(case: EvalCase) -> dict[str, Any]:
    res = analyze_pr(case.diff, body=case.body, checks=case.checks)
    alerts = res["alerts"]
    got_verdict = _verdict_from_alerts(alerts)
    joined = " ".join(str(a.get("message") or "") for a in alerts).lower()
    missing_kw = [kw for kw in case.expected_keywords if kw.lower() not in joined]
    # Note: non-test critical paths trigger a `fix` reminder for missing tests; ignore only for clean controls
    verdict_ok = got_verdict == case.expected_verdict
    passed = verdict_ok and not missing_kw
    return {
        "id": case.id,
        "stack": case.stack,
        "expected": case.expected_verdict,
        "got": got_verdict,
        "missing_keywords": missing_kw,
        "alert_count": len(alerts),
        "passed": passed,
    }


def run_all() -> dict[str, Any]:
    results = [run_eval_case(c) for c in EVAL_CASES]
    passed = sum(1 for r in results if r["passed"])
    false_blockers = sum(1 for r in results if r["expected"] == "clean" and r["got"] == "blocker")
    return {
        "total": len(results),
        "passed": passed,
        "false_blockers": false_blockers,
        "results": results,
    }


def main() -> int:
    summary = run_all()
    print(json.dumps(summary, indent=2))
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
