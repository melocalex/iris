"""Tests for dialect detection, dialect-aware splitting/rules, ORM migration analyzers, and preflight wiring."""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from agents.iris.analyzers import (
    analyze_liquibase_changelog,
    analyze_prisma_schema,
    analyze_python_migration,
    analyze_rails_migration,
    analyze_sql_migration,
    detect_dialect,
    migration_kind,
    normalize_dialect,
    split_sql_statements,
)
from agents.iris.preflight import analyze_pr


def _msgs(findings: list[dict]) -> str:
    return " | ".join(f"{f['severity']}:{f['message']}" for f in findings)


def test_dialect_aliases_and_detection() -> None:
    assert normalize_dialect("MariaDB") == "mysql" and normalize_dialect("mssql") == "sqlserver"
    assert normalize_dialect(None) is None
    with pytest.raises(ValueError):
        normalize_dialect("db2")
    assert detect_dialect("db/mysql/V1__x.sql", "") == "mysql"
    assert detect_dialect("m/001.sql", "CREATE TABLE `t` (id INT AUTO_INCREMENT) ENGINE=InnoDB;") == "mysql"
    assert detect_dialect("m/001.sql", "CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT);") == "sqlite"
    assert detect_dialect("m/001.sql", "ALTER TABLE [dbo].[T] ADD [C] NVARCHAR(MAX)\nGO\n") == "sqlserver"
    assert detect_dialect("m/001.sql", "ALTER TABLE t ADD (c VARCHAR2(10));\n/\n") == "oracle"
    assert detect_dialect("m/001.sql", "ALTER TABLE t ADD COLUMN c int;") is None


def test_dialect_aware_splitting() -> None:
    mysql = "# note; with semicolon\nINSERT INTO `a;b` VALUES ('x\\';y');\nDELIMITER $$\nCREATE TRIGGER t BEFORE INSERT ON a FOR EACH ROW BEGIN SET NEW.x = 1; END$$\nDELIMITER ;\nSELECT 1;"
    assert len(split_sql_statements(mysql, "mysql")) == 3
    tsql = "CREATE TABLE [a;b] (id int)\nGO\nSELECT 1\ngo\n"
    assert split_sql_statements(tsql, "sqlserver") == ["CREATE TABLE [a;b] (id int)", "SELECT 1"]
    oracle = "CREATE OR REPLACE PROCEDURE p AS BEGIN NULL; NULL; END;\n/\nALTER TABLE t ADD (c NUMBER(1));\n"
    stmts = split_sql_statements(oracle, "oracle")
    assert len(stmts) == 2 and stmts[0].startswith("CREATE OR REPLACE PROCEDURE")


def test_postgres_only_rules_do_not_leak_into_other_dialects() -> None:
    sql = "CREATE INDEX idx ON orders (user_id);"
    assert "CONCURRENTLY" in _msgs(analyze_sql_migration("m.sql", sql, "postgres"))
    for dialect in ("mysql", "sqlite"):
        assert analyze_sql_migration("m.sql", sql, dialect) == []


def test_generic_rules_cover_every_dialect_syntax() -> None:
    # ADD without COLUMN keyword (MySQL / SQL Server), multi-action ALTER, Oracle parenthesised ADD
    assert "NOT NULL" in _msgs(analyze_sql_migration("m.sql", "ALTER TABLE t ADD c INT NOT NULL", "sqlserver"))
    multi = "ALTER TABLE t ADD COLUMN a int NOT NULL DEFAULT 0, ADD COLUMN b int NOT NULL"
    assert "blocker:ADD COLUMN" in _msgs(analyze_sql_migration("m.sql", multi, "postgres"))
    assert "NOT NULL" in _msgs(analyze_sql_migration("m.sql", "ALTER TABLE t ADD (c NUMBER NOT NULL)", "oracle"))
    assert analyze_sql_migration("m.sql", "ALTER TABLE t ADD COLUMN id bigint GENERATED ALWAYS AS IDENTITY NOT NULL", "postgres") == []
    assert "DROP" in _msgs(analyze_sql_migration("m.sql", "ALTER TABLE `t` DROP `legacy`", "mysql"))
    assert "Renaming" in _msgs(analyze_sql_migration("m.sql", "ALTER TABLE `t` CHANGE `a` `b` INT", "mysql"))
    assert "Renaming" not in _msgs(analyze_sql_migration("m.sql", "ALTER TABLE `t` CHANGE `a` `a` BIGINT", "mysql"))
    assert "Renaming" in _msgs(analyze_sql_migration("m.sql", "EXEC sp_rename 'dbo.T.a', 'b', 'COLUMN'", "sqlserver"))


def test_dialect_specific_lock_rules() -> None:
    assert "ALGORITHM=INPLACE" in _msgs(analyze_sql_migration("m.sql", "ALTER TABLE t MODIFY COLUMN c BIGINT", "mysql"))
    pinned = "ALTER TABLE t MODIFY COLUMN c BIGINT, ALGORITHM=INPLACE, LOCK=NONE"
    assert analyze_sql_migration("m.sql", pinned, "mysql") == []
    assert "foreign_key_checks" in _msgs(
        analyze_sql_migration("m.sql", "ALTER TABLE c ADD CONSTRAINT fk FOREIGN KEY (p) REFERENCES p(id)", "mysql")
    )
    sqlite = analyze_sql_migration("m.sql", "ALTER TABLE t ALTER COLUMN c TYPE int", "sqlite")
    assert sqlite and sqlite[0]["severity"] == "blocker" and "12-step" in sqlite[0]["message"]
    assert "NOT NULL" in _msgs(analyze_sql_migration("m.sql", "ALTER TABLE t ADD COLUMN c TEXT NOT NULL", "sqlite"))
    assert "ONLINE = ON" in _msgs(analyze_sql_migration("m.sql", "CREATE INDEX ix ON T (c)", "sqlserver"))
    assert "NOCHECK" in _msgs(analyze_sql_migration("m.sql", "ALTER TABLE T ADD CONSTRAINT ck CHECK (c > 0)", "sqlserver"))
    assert analyze_sql_migration("m.sql", "ALTER TABLE T WITH NOCHECK ADD CONSTRAINT ck CHECK (c > 0)", "sqlserver") == []
    assert "NOVALIDATE" in _msgs(analyze_sql_migration("m.sql", "ALTER TABLE t ADD CONSTRAINT ck CHECK (c > 0)", "oracle"))
    assert analyze_sql_migration("m.sql", "CREATE INDEX ix ON t (c) ONLINE", "oracle") == []


def test_migration_kind_detection() -> None:
    assert migration_kind("app/migrations/0001_initial.py") == "python"
    assert migration_kind("alembic/versions/abc_add.py") == "python"
    assert migration_kind("app/migrations/__init__.py") is None
    assert migration_kind("db/migrate/2026_add.rb") == "rails"
    assert migration_kind("prisma/schema.prisma") == "prisma"
    assert migration_kind("src/main/resources/db/changelog/001.xml") == "liquibase"
    assert migration_kind("src/app.py") is None


def test_django_and_alembic_operations() -> None:
    django = """
from django.db import migrations, models
class Migration(migrations.Migration):
    operations = [
        migrations.AddField('a', 'b', models.IntegerField(default=0)),
        migrations.AddField(model_name='a', name='tags', field=models.ManyToManyField('t')),
        migrations.AddField(model_name='a', name='c', field=models.IntegerField(null=True)),
        migrations.RenameField('a', 'old', 'new'),
        migrations.AddIndex(model_name='a', index=models.Index(fields=['b'], name='i')),
        migrations.RunSQL("ALTER TABLE a DROP COLUMN legacy"),
    ]
"""
    out = analyze_python_migration("app/migrations/0002.py", django)
    text = _msgs(out)
    assert text.count("NOT NULL") == 1 and "Renaming" in text and "AddIndexConcurrently" in text and "DROP" in text
    assert "AddIndexConcurrently" not in _msgs(analyze_python_migration("app/migrations/0002.py", django, "mysql"))

    alembic = """
from alembic import op
import sqlalchemy as sa
def upgrade():
    op.add_column('t', sa.Column('c', sa.Integer(), nullable=False))
    op.add_column('t', sa.Column('d', sa.Integer(), nullable=False, server_default='0'))
    op.alter_column('t', 'e', nullable=False)
    op.alter_column('t', 'f', new_column_name='g')
    op.create_index('ix', 't', ['c'], postgresql_concurrently=True)
    op.create_index('ix2', 't', ['d'])
"""
    text = _msgs(analyze_python_migration("alembic/versions/x.py", alembic))
    assert text.count("NOT NULL column") == 1 and "blocker:[Alembic] Making an existing column NOT NULL" in text
    assert "Renaming" in text and text.count("postgresql_concurrently") == 1

    partial = "        migrations.RemoveField(\n            model_name='a',"
    assert "Dropping" in _msgs(analyze_python_migration("app/migrations/0003.py", partial))


def test_rails_prisma_liquibase() -> None:
    rails = (
        "add_column :users, :age, :integer, null: false\n"
        "add_column :users, :role, :string, null: false, default: 'member'\n"
        "add_index :users, :age, algorithm: :concurrently\n"
        "remove_column :users, :legacy # cleanup\n"
        "change_column_null :users, :email, false\n"
    )
    text = _msgs(analyze_rails_migration("db/migrate/1_x.rb", rails))
    assert text.count("NOT NULL column") == 1 and "Dropping" in text and "concurrently" not in text
    assert "blocker:[Rails] Making an existing column NOT NULL" in text

    prisma = (
        "  region String\n"
        "  nickname String?\n"
        "  createdAt DateTime @default(now())\n"
        "model Invoice {\n  id Int @id\n  total Decimal\n}\n"
    )
    out = analyze_prisma_schema("prisma/schema.prisma", prisma)
    assert len(out) == 1 and "`region`" in out[0]["message"]

    xml = (
        '<changeSet id="1"><addColumn tableName="t"><column name="c" type="int">'
        '<constraints nullable="false"/></column></addColumn></changeSet>'
        '<changeSet id="2"><addColumn tableName="t"><column name="d" type="int" defaultValueNumeric="0">'
        '<constraints nullable="false"/></column></addColumn></changeSet>'
        '<changeSet id="3"><dropTable tableName="old"/></changeSet>'
    )
    text = _msgs(analyze_liquibase_changelog("db/changelog/001.xml", xml))
    assert text.count("NOT NULL column") == 1 and "Dropping" in text


def test_preflight_uses_configured_dialect_and_skips_test_reminder_for_migrations() -> None:
    diff = (
        "diff --git a/migrations/001.sql b/migrations/001.sql\n@@ -0,0 +1 @@\n"
        "+CREATE INDEX idx ON orders (user_id);\n"
    )
    assert "CONCURRENTLY" in _msgs(analyze_pr(diff)["alerts"])
    assert analyze_pr(diff, sql_dialect="mysql")["alerts"] == []
    with tempfile.TemporaryDirectory() as tmp:
        rules = Path(tmp) / "preflight.yml"
        rules.write_text(
            "sql:\n  dialect: postgres\n  dialect_paths:\n    - path_regex: '^migrations/'\n      dialect: mariadb\n",
            encoding="utf-8",
        )
        res = analyze_pr(diff, custom_rules_path=rules)
    assert res["alerts"] == []

    django_diff = (
        "diff --git a/app/payments/migrations/0002_memo.py b/app/payments/migrations/0002_memo.py\n@@ -0,0 +1,2 @@\n"
        "+from django.db import migrations, models\n"
        "+ops = [migrations.AddField('p', 'memo', models.TextField(null=True))]\n"
    )
    assert analyze_pr(django_diff)["alerts"] == []


def test_ddl_inside_blocks_is_still_checked() -> None:
    do_block = "DO $$ BEGIN ALTER TABLE t ADD COLUMN c int NOT NULL; END $$;"
    assert "NOT NULL" in _msgs(analyze_sql_migration("m.sql", do_block, "postgres"))
    tsql = "BEGIN TRAN\nALTER TABLE T DROP COLUMN legacy\nCOMMIT\nGO\n"
    assert "DROP" in _msgs(analyze_sql_migration("m.sql", tsql, "sqlserver"))
    fn = "CREATE FUNCTION f() RETURNS void AS $$ BEGIN ALTER TABLE t RENAME COLUMN a TO b; END $$ LANGUAGE plpgsql;"
    assert "Renaming" in _msgs(analyze_sql_migration("m.sql", fn, "postgres"))


def test_spoofed_dialect_hints_cannot_remove_blockers() -> None:
    sql = "-- `x` ENGINE=InnoDB AUTO_INCREMENT\nALTER TABLE accounts ALTER COLUMN region SET NOT NULL;"
    assert detect_dialect("migrations/001_add_oracle_prices.sql", sql) is None
    for path in ("migrations/001_add_oracle_prices.sql", "db/mysql/001.sql"):
        assert "blocker:" in _msgs(analyze_sql_migration(path, sql))


def test_a5_oracle_anonymous_blocks_are_checked_but_stored_units_are_not() -> None:
    anon = "BEGIN\n  EXECUTE IMMEDIATE 'ALTER TABLE orders DROP COLUMN legacy';\nEND;\n/\n"
    assert "DROP" in _msgs(analyze_sql_migration("db/oracle/V9.sql", anon, "oracle"))
    unit = "CREATE OR REPLACE PROCEDURE p AS BEGIN EXECUTE IMMEDIATE 'ALTER TABLE t DROP COLUMN c'; END;\n/\n"
    assert analyze_sql_migration("db/oracle/V9.sql", unit, "oracle") == []


def test_a6_quoted_and_bracketed_table_names_with_spaces() -> None:
    assert "NOT NULL" in _msgs(analyze_sql_migration("m.sql", "ALTER TABLE [dbo].[Order Items] ADD [Gift Note] NVARCHAR(10) NOT NULL", "sqlserver"))
    assert "DROP" in _msgs(analyze_sql_migration("m.sql", 'ALTER TABLE "public"."user accounts" DROP COLUMN legacy', "postgres"))
    assert "NOT NULL" in _msgs(analyze_sql_migration("m.sql", "ALTER TABLE `my db`.`my table` ADD c INT NOT NULL", "mysql"))


def test_a7_prisma_new_model_state_resets_per_hunk() -> None:
    diff = (
        "diff --git a/prisma/schema.prisma b/prisma/schema.prisma\n"
        "@@ -1,3 +1,4 @@\n"
        "+model Coupon {\n"
        "+  code String @id\n"
        " }\n"
        "@@ -20,4 +21,5 @@ model Account {\n"
        "   id Int @id\n"
        "+  region String\n"
        " }\n"
    )
    alerts = analyze_pr(diff)["alerts"]
    assert any("`region`" in a["message"] for a in alerts)
    # A field added under an unchanged (context) model header is still in an existing model.
    ctx_diff = (
        "diff --git a/prisma/schema.prisma b/prisma/schema.prisma\n@@ -1,3 +1,4 @@\n"
        " model Account {\n   id Int @id\n+  tier String\n }\n"
    )
    assert any("`tier`" in a["message"] for a in analyze_pr(ctx_diff)["alerts"])


def test_b1_execute_immediate_literal_is_analyzed_as_complete_sql() -> None:
    sql = "BEGIN\n  EXECUTE IMMEDIATE 'ALTER TABLE t ADD (a INT DEFAULT 0, b INT NOT NULL)';\nEND;\n/\n"
    findings = analyze_sql_migration("db/oracle/V10.sql", sql, "oracle")
    assert [f["severity"] for f in findings] == ["blocker"] and "NOT NULL" in findings[0]["message"]
    # Escaped quotes inside the literal, and each dynamic statement reported exactly once.
    sql2 = (
        "BEGIN EXECUTE IMMEDIATE 'ALTER TABLE t ADD (c VARCHAR2(5) DEFAULT ''x'' NOT NULL)';"
        " EXECUTE IMMEDIATE 'ALTER TABLE t DROP COLUMN legacy'; END;\n/\n"
    )
    assert [f["message"].count("DROP") for f in analyze_sql_migration("db/oracle/V10.sql", sql2, "oracle")] == [1]

