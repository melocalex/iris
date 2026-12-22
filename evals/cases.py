"""Curated multi-stack PR eval cases: real-world defect classes plus clean controls (zero false blockers).

Modeled after common production bugs across PostgreSQL, MySQL/MariaDB, SQLite, SQL Server, Oracle,
Django/Alembic/Rails/Prisma/Liquibase migrations, Python/FastAPI, TypeScript, React UIs, and GitHub
Actions — 100% synthetic and open-source safe. Every dialect has a clean control so a rule written for
one database cannot leak into another as a false blocker.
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
        id="clean-page-count", stack="typescript", lens="integrity", expected_verdict="clean",
        expected_keywords=(), diff='diff --git a/src/list.ts b/src/list.ts\n@@ -0,0 +1,1 @@\n+const total = pages[0]?.total ?? 0;\n',
    ),
    EvalCase(
        id="clean-list-count", stack="typescript", lens="integrity", expected_verdict="clean",
        expected_keywords=(), diff='diff --git a/src/list.ts b/src/list.ts\n@@ -0,0 +1,2 @@\n+const rows = results.data?.items ?? [];\n+const total = results.data?.total ?? 0;\n',
    ),
    EvalCase(
        id="order-total", stack="typescript", lens="integrity", expected_verdict="blocker",
        expected_keywords=(), diff='diff --git a/src/list.ts b/src/list.ts\n@@ -0,0 +1,1 @@\n+const total = order.total ?? 0;\n',
    ),
    EvalCase(
        id="ambiguous-total", stack="typescript", lens="integrity", expected_verdict="nonblocking",
        expected_keywords=(), diff='diff --git a/src/list.ts b/src/list.ts\n@@ -0,0 +1,1 @@\n+const total = result.total ?? 0;\n',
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
    # --- Multi-dialect SQL: one hazard + one clean control per dialect (PG-only rules must not leak) ---
    EvalCase(
        id="mysql-modify-column-copy",
        stack="mysql/flyway",
        lens="rolling-migration",
        expected_verdict="nonblocking",
        expected_keywords=("ALGORITHM=INPLACE", "MySQL"),
        diff=(
            "diff --git a/db/mysql/V3__widen_total.sql b/db/mysql/V3__widen_total.sql\n"
            "@@ -0,0 +1,2 @@\n"
            "+ALTER TABLE `orders`\n"
            "+  MODIFY COLUMN `total` DECIMAL(14,2) NOT NULL; # widen precision\n"
        ),
    ),
    EvalCase(
        id="clean-mysql-online-index",
        stack="mysql",
        lens="control",
        expected_verdict="clean",
        expected_keywords=(),
        diff=(
            "diff --git a/db/mysql/V4__orders_user_idx.sql b/db/mysql/V4__orders_user_idx.sql\n"
            "@@ -0,0 +1,1 @@\n"
            "+CREATE INDEX idx_orders_user ON `orders` (`user_id`);\n"
        ),
    ),
    EvalCase(
        id="sqlite-add-unique-column",
        stack="sqlite",
        lens="rolling-migration",
        expected_verdict="blocker",
        expected_keywords=("UNIQUE", "SQLite"),
        diff=(
            "diff --git a/db/sqlite/0004_email.sql b/db/sqlite/0004_email.sql\n"
            "@@ -0,0 +1,1 @@\n"
            "+ALTER TABLE users ADD COLUMN email TEXT UNIQUE;\n"
        ),
    ),
    EvalCase(
        id="clean-sqlite-nullable-column",
        stack="sqlite",
        lens="control",
        expected_verdict="clean",
        expected_keywords=(),
        diff=(
            "diff --git a/db/sqlite/0005_nickname.sql b/db/sqlite/0005_nickname.sql\n"
            "@@ -0,0 +1,2 @@\n"
            "+ALTER TABLE users ADD COLUMN nickname TEXT;\n"
            "+CREATE INDEX idx_users_nickname ON users (nickname);\n"
        ),
    ),
    EvalCase(
        id="sqlserver-not-null-go-batches",
        stack="sqlserver",
        lens="rolling-migration",
        expected_verdict="blocker",
        expected_keywords=("NOT NULL", "SQL Server"),
        diff=(
            "diff --git a/db/mssql/0012_region.sql b/db/mssql/0012_region.sql\n"
            "@@ -0,0 +1,4 @@\n"
            "+ALTER TABLE [dbo].[Orders]\n"
            "+  ADD [Region] NVARCHAR(10) NOT NULL\n"
            "+GO\n"
            "+SELECT 1\n"
        ),
    ),
    EvalCase(
        id="clean-sqlserver-online-index",
        stack="sqlserver",
        lens="control",
        expected_verdict="clean",
        expected_keywords=(),
        diff=(
            "diff --git a/db/mssql/0013_ix.sql b/db/mssql/0013_ix.sql\n"
            "@@ -0,0 +1,2 @@\n"
            "+CREATE NONCLUSTERED INDEX IX_Orders_UserId ON [dbo].[Orders] ([UserId])\n"
            "+  WITH (ONLINE = ON);\n"
        ),
    ),
    EvalCase(
        id="oracle-add-not-null-paren",
        stack="oracle/liquibase-sql",
        lens="rolling-migration",
        expected_verdict="blocker",
        expected_keywords=("NOT NULL", "Oracle"),
        diff=(
            "diff --git a/db/oracle/V7__region.sql b/db/oracle/V7__region.sql\n"
            "@@ -0,0 +1,1 @@\n"
            "+ALTER TABLE orders ADD (region VARCHAR2(10) NOT NULL, note VARCHAR2(200));\n"
        ),
    ),
    EvalCase(
        id="clean-oracle-online-index",
        stack="oracle",
        lens="control",
        expected_verdict="clean",
        expected_keywords=(),
        diff=(
            "diff --git a/db/oracle/V8__region_idx.sql b/db/oracle/V8__region_idx.sql\n"
            "@@ -0,0 +1,1 @@\n"
            "+CREATE INDEX ix_orders_region ON orders (region) ONLINE;\n"
        ),
    ),
    EvalCase(
        id="oracle-execute-immediate-not-null",
        stack="oracle/plsql",
        lens="rolling-migration",
        expected_verdict="blocker",
        expected_keywords=("NOT NULL", "Oracle"),
        diff=(
            "diff --git a/db/oracle/V10__dyn_region.sql b/db/oracle/V10__dyn_region.sql\n"
            "@@ -0,0 +1,4 @@\n"
            "+BEGIN\n"
            "+  EXECUTE IMMEDIATE 'ALTER TABLE orders ADD (flag NUMBER(1) DEFAULT 0, region VARCHAR2(10) NOT NULL)';\n"
            "+END;\n"
            "+/\n"
        ),
    ),
    # --- ORM migration tools ---
    EvalCase(
        id="django-addfield-not-null",
        stack="python/django",
        lens="rolling-migration",
        expected_verdict="blocker",
        expected_keywords=("NOT NULL", "Django"),
        diff=(
            "diff --git a/app/billing/migrations/0007_invoice_currency.py b/app/billing/migrations/0007_invoice_currency.py\n"
            "@@ -0,0 +1,9 @@\n"
            "+from django.db import migrations, models\n"
            "+class Migration(migrations.Migration):\n"
            "+    dependencies = [('billing', '0006_auto')]\n"
            "+    operations = [\n"
            "+        migrations.AddField(\n"
            "+            model_name='invoice', name='currency',\n"
            "+            field=models.CharField(max_length=3, default='USD'),\n"
            "+        ),\n"
            "+    ]\n"
        ),
    ),
    EvalCase(
        id="clean-django-nullable-field",
        stack="python/django",
        lens="control",
        expected_verdict="clean",
        expected_keywords=(),
        diff=(
            "diff --git a/app/billing/migrations/0008_invoice_memo.py b/app/billing/migrations/0008_invoice_memo.py\n"
            "@@ -0,0 +1,6 @@\n"
            "+from django.db import migrations, models\n"
            "+class Migration(migrations.Migration):\n"
            "+    dependencies = [('billing', '0007_invoice_currency')]\n"
            "+    operations = [\n"
            "+        migrations.AddField('invoice', 'memo', models.TextField(null=True)),\n"
            "+    ]\n"
        ),
    ),
    EvalCase(
        id="alembic-drop-column",
        stack="python/alembic",
        lens="rolling-migration",
        expected_verdict="blocker",
        expected_keywords=("Dropping", "Alembic"),
        diff=(
            "diff --git a/alembic/versions/3f2a_drop_legacy.py b/alembic/versions/3f2a_drop_legacy.py\n"
            "@@ -0,0 +1,4 @@\n"
            "+from alembic import op\n"
            "+revision = '3f2a'\n"
            "+def upgrade():\n"
            "+    op.drop_column('accounts', 'legacy_code')\n"
        ),
    ),
    EvalCase(
        id="rails-index-not-concurrent",
        stack="ruby/rails",
        lens="rolling-migration",
        expected_verdict="nonblocking",
        expected_keywords=("concurrently",),
        diff=(
            "diff --git a/db/migrate/20261201120000_index_orders.rb b/db/migrate/20261201120000_index_orders.rb\n"
            "@@ -0,0 +1,5 @@\n"
            "+class IndexOrders < ActiveRecord::Migration[7.1]\n"
            "+  def change\n"
            "+    add_index :orders, :user_id\n"
            "+  end\n"
            "+end\n"
        ),
    ),
    EvalCase(
        id="prisma-required-field",
        stack="typescript/prisma",
        lens="rolling-migration",
        expected_verdict="blocker",
        expected_keywords=("@default", "Prisma"),
        diff=(
            "diff --git a/prisma/schema.prisma b/prisma/schema.prisma\n"
            "@@ -12,6 +12,7 @@ model Account {\n"
            "   id     Int    @id @default(autoincrement())\n"
            "+  region String\n"
            " }\n"
        ),
    ),
    EvalCase(
        id="liquibase-rename-column",
        stack="java/liquibase",
        lens="rolling-migration",
        expected_verdict="blocker",
        expected_keywords=("Renaming", "Liquibase"),
        diff=(
            "diff --git a/db/changelog/changes/004-rename.yaml b/db/changelog/changes/004-rename.yaml\n"
            "@@ -0,0 +1,7 @@\n"
            "+databaseChangeLog:\n"
            "+  - changeSet:\n"
            "+      id: 4\n"
            "+      changes:\n"
            "+        - renameColumn:\n"
            "+            tableName: accounts\n"
            "+            oldColumnName: name\n"
        ),
    ),
    EvalCase(
        id="py-unparseable-hunk-verify-false",
        stack="python/requests",
        lens="security",
        expected_verdict="blocker",
        expected_keywords=("verify=False",),
        diff=(
            "diff --git a/app/client.py b/app/client.py\n"
            "@@ -20,1 +20,3 @@ def fetch(url, flag):\n"
            "+    else:\n"
            "+        resp = requests.get(url, verify=False, timeout=5)\n"
            "+        return resp.text\n"
        ),
    ),
    EvalCase(
        id="py-tls-after-docstring-end",
        stack="python/requests",
        lens="security",
        expected_verdict="blocker",
        expected_keywords=("verify=False",),
        diff=(
            "diff --git a/app/client.py b/app/client.py\n"
            "@@ -20,4 +20,5 @@ def fetch(url):\n"
            "     The caller closes the response.\n"
            "     \"\"\"\n"
            "+    resp = requests.get(url, verify=False, timeout=5)\n"
            "     return resp.text\n"
            " \n"
        ),
    ),
    EvalCase(
        id="clean-py-docstring-end",
        stack="python/requests",
        lens="control",
        expected_verdict="clean",
        expected_keywords=(),
        diff=(
            "diff --git a/app/client.py b/app/client.py\n"
            "@@ -20,4 +20,5 @@ def fetch(url):\n"
            "+    Never pass verify=False here. Do not call eval(data).\n"
            "     \"\"\"\n"
            "     resp = requests.get(url, timeout=5)\n"
            "     return resp.text\n"
            " \n"
        ),
    ),
    EvalCase(
        id="clean-py-docstring-and-bounded-while",
        stack="python/worker",
        lens="control",
        expected_verdict="clean",
        expected_keywords=(),
        diff=(
            "diff --git a/app/worker.py b/app/worker.py\n"
            "@@ -10,1 +10,8 @@ def run(url):\n"
            "+    else:\n"
            "+        note = \"\"\"\n"
            "+        Never pass verify=False or call eval(data) in production.\n"
            "+        \"\"\"\n"
            "+        while True:\n"
            "+            if check(url, note):\n"
            "+                break\n"
        ),
    ),
)
