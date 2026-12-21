"""12 curated multi-stack PR eval cases (9 real-world defect classes + 3 clean controls).

Modeled after common production bugs across PostgreSQL, Python/FastAPI, TypeScript/Prisma,
Go HTTP services, React UIs, and GitHub Actions — 100% synthetic and open-source safe.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class EvalCase:
    id: str
    stack: str
    lens: str
    expected_verdict: str  # blocker | nonblocking | clean
    expected_keywords: tuple[str, ...]
    diff: str
    body: str = ""
    checks: list[dict[str, Any]] = field(default_factory=list)


EVAL_CASES: tuple[EvalCase, ...] = (
    EvalCase(
        id="pg-multiline-not-null",
        stack="postgres/prisma",
        lens="rolling-migration",
        expected_verdict="blocker",
        expected_keywords=("NOT NULL", "DEFAULT"),
        diff=(
            "diff --git a/migrations/20261201_add_region.sql b/migrations/20261201_add_region.sql\n"
            "@@ -0,0 +1,3 @@\n"
            "+ALTER TABLE accounts\n"
            "+  ADD COLUMN region text\n"
            "+  NOT NULL;\n"
        ),
    ),
    EvalCase(
        id="pg-index-lock",
        stack="postgres/sqlalchemy",
        lens="rolling-migration",
        expected_verdict="nonblocking",
        expected_keywords=("CONCURRENTLY",),
        diff=(
            "diff --git a/migrations/20261202_idx.sql b/migrations/20261202_idx.sql\n"
            "@@ -0,0 +1,2 @@\n"
            "+CREATE INDEX idx_invoices_org\n"
            "+  ON invoices (org_id);\n"
        ),
    ),
    EvalCase(
        id="ts-prisma-status-toctou",
        stack="typescript/prisma",
        lens="concurrency",
        expected_verdict="blocker",
        expected_keywords=("TOCTOU",),
        diff=(
            "diff --git a/src/billing/capture.ts b/src/billing/capture.ts\n"
            "@@ -10,4 +10,5 @@\n"
            "+await db.payment.update({\n"
            "+  where: { id },\n"
            "+  data: { status: 'CAPTURED' },\n"
            "+});\n"
        ),
    ),
    EvalCase(
        id="ts-silent-money-fallback",
        stack="typescript/express",
        lens="integrity",
        expected_verdict="blocker",
        expected_keywords=("monetary",),
        diff=(
            "diff --git a/src/checkout/total.ts b/src/checkout/total.ts\n"
            "@@ -1,2 +1,2 @@\n"
            "+const totalAmount = payload.amount ?? 0;\n"
        ),
    ),
    EvalCase(
        id="py-fastapi-tls-disabled",
        stack="python/fastapi",
        lens="security",
        expected_keywords=("verify=False",),
        expected_verdict="blocker",
        diff=(
            "diff --git a/app/webhooks/client.py b/app/webhooks/client.py\n"
            "@@ -1,3 +1,3 @@\n"
            "+import requests\n"
            "+def send(url):\n"
            "+    return requests.get(url, verify=False, timeout=5)\n"
        ),
    ),
    EvalCase(
        id="py-unbounded-retry-loop",
        stack="python/worker",
        lens="scale",
        expected_verdict="blocker",
        expected_keywords=("while True",),
        diff=(
            "diff --git a/app/worker/poller.py b/app/worker/poller.py\n"
            "@@ -1,3 +1,3 @@\n"
            "+def poll():\n"
            "+    while True:\n"
            "+        fetch_jobs()\n"
        ),
    ),
    EvalCase(
        id="py-secret-in-logs",
        stack="python/django",
        lens="security",
        expected_verdict="blocker",
        expected_keywords=("secret/PII",),
        diff=(
            "diff --git a/app/auth/service.py b/app/auth/service.py\n"
            "@@ -1,3 +1,3 @@\n"
            "+def login(api_key):\n"
            "+    logger.info(api_key)\n"
        ),
    ),
    EvalCase(
        id="react-svg-keydown-focus",
        stack="typescript/react",
        lens="input",
        expected_verdict="nonblocking",
        expected_keywords=("onKeyDown",),
        diff=(
            "diff --git a/src/components/Canvas.tsx b/src/components/Canvas.tsx\n"
            "@@ -1,1 +1,1 @@\n"
            "+return <svg tabIndex={0} onKeyDown={handleKey} />;\n"
        ),
    ),
    EvalCase(
        id="ci-no-verify-and-red-check",
        stack="github-actions",
        lens="security",
        expected_verdict="blocker",
        expected_keywords=("--no-verify", "Failing CI check"),
        body="Emergency push used --no-verify to skip hooks.",
        checks=[{"name": "unit-tests", "conclusion": "failure"}],
        diff=(
            "diff --git a/src/app.py b/src/app.py\n"
            "@@ -1,1 +1,1 @@\n"
            "+x = 1\n"
        ),
    ),
    # --- 3 Clean control PRs (must produce zero false blockers!) ---
    EvalCase(
        id="clean-py-helper",
        stack="python/fastapi",
        lens="control",
        expected_verdict="clean",
        expected_keywords=(),
        diff=(
            "diff --git a/app/utils/math.py b/app/utils/math.py\n"
            "@@ -1,2 +1,2 @@\n"
            "+def clamp(v: int, lo: int, hi: int) -> int:\n"
            "+    return max(lo, min(hi, v))\n"
        ),
    ),
    EvalCase(
        id="clean-ts-commented-tls",
        stack="typescript/node",
        lens="control",
        expected_verdict="clean",
        expected_keywords=(),
        diff=(
            "diff --git a/src/docs/note.ts b/src/docs/note.ts\n"
            "@@ -1,2 +1,2 @@\n"
            "+// Never pass rejectUnauthorized: false in production\n"
            "+export const SAFE_TLS = true;\n"
        ),
    ),
    EvalCase(
        id="clean-pg-concurrent-index",
        stack="postgres",
        lens="control",
        expected_verdict="clean",
        expected_keywords=(),
        diff=(
            "diff --git a/migrations/20261203_safe_idx.sql b/migrations/20261203_safe_idx.sql\n"
            "@@ -0,0 +1,2 @@\n"
            "+CREATE INDEX CONCURRENTLY idx_events_ts\n"
            "+  ON events (created_at);\n"
        ),
    ),
)
