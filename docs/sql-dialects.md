# Databases and Migration Tools (Stage 0)

Stage 0 checks schema migrations for rolling-deploy and lock hazards before any LLM runs.

## SQL dialects

| Dialect | Aliases | Dialect-specific rules |
| --- | --- | --- |
| PostgreSQL (default) | `postgres`, `postgresql`, `pg` | `CREATE INDEX` without `CONCURRENTLY`; `ADD CONSTRAINT` FK/CHECK without `NOT VALID`; `SET NOT NULL` (blocker); `ALTER COLUMN TYPE`; enum `RENAME VALUE`; `DROP TYPE` |
| MySQL / MariaDB | `mysql`, `mariadb` | `MODIFY`/`CHANGE COLUMN` needs `ALGORITHM=COPY` unless pinned `ALGORITHM=INPLACE, LOCK=NONE`; adding a FOREIGN KEY copies the table unless `foreign_key_checks=OFF`; `CHANGE a b` with a new name is a rename |
| SQLite | `sqlite`, `sqlite3` | `ADD COLUMN` with `PRIMARY KEY`/`UNIQUE`, a `CURRENT_*` or expression default, or `STORED` generated column fails; `ALTER COLUMN`/`MODIFY`/`ADD|DROP CONSTRAINT` are unsupported (use the 12-step rebuild) |
| SQL Server | `sqlserver`, `mssql`, `tsql` | `CREATE INDEX` without `WITH (ONLINE = ON)`; FK/CHECK without `WITH NOCHECK`; `ALTER COLUMN` size-of-data changes; `sp_rename` |
| Oracle | `oracle`, `plsql` | `CREATE INDEX` without `ONLINE`; constraints without `ENABLE NOVALIDATE`; `MODIFY` on populated columns |

Generic rules apply to every dialect: `ADD [COLUMN] ... NOT NULL` without `DEFAULT` (blocker; identity,
auto-increment and generated columns are exempt), `DROP COLUMN/TABLE` (blocker), `RENAME` (blocker), and
the PostgreSQL-syntax blockers (`SET NOT NULL`, enum `RENAME VALUE`, `DROP TYPE`). A wrong or spoofed
dialect guess can therefore only change dialect-specific `fix` rules, never remove a blocker.
`ALTER TABLE` is found anywhere in a statement, including DDL inside `DO $$ ... $$` blocks and T-SQL
transactions. `EXECUTE IMMEDIATE '...'` literals in PL/SQL blocks are unescaped and checked as
statements of their own.

Rules that depend on the edition or version (online index builds, MySQL INSTANT/INPLACE support) are
`fix`, never `blocker`, because a blocker becomes `REQUEST_CHANGES` on GitHub.

The splitter understands each dialect's syntax: MySQL backticks, `#` comments, backslash escapes and
`DELIMITER` blocks; SQL Server `[identifiers]` and `GO` batches; Oracle `/` terminators and PL/SQL
blocks; PostgreSQL dollar-quoted bodies.

## How the dialect is chosen

1. `config/preflight.yml` → `sql.dialect_paths` (first `path_regex` match), then `sql.dialect`.
2. Directory names such as `db/mysql/`, `migrations_sqlite/`, `mssql/`, `oracle/`. File names never count.
3. Syntax hints, ignoring comments and string literals (backticks + `ENGINE=` → MySQL, `AUTOINCREMENT`/`PRAGMA` → SQLite, `GO`/`NVARCHAR(`
   → SQL Server, `VARCHAR2`/`/` → Oracle, `CONCURRENTLY`/`$$`/`::` → PostgreSQL). Ties are ignored.
4. PostgreSQL.

```yaml
# config/preflight.yml
sql:
  dialect: postgres
  dialect_paths:
    - path_regex: "^services/legacy/db/"
      dialect: mariadb
    - path_regex: "^apps/mobile/.*\\.sql$"
      dialect: sqlite
```

`analyze_pr(diff, sql_dialect="mysql")` sets the default dialect from code.

## Migration tools

| Tool | Files | Checks |
| --- | --- | --- |
| Flyway, Prisma Migrate, plain SQL | `*.sql` (`V1__x.sql`, `prisma/migrations/*/migration.sql`) | SQL rules above |
| Django | `*/migrations/*.py` | `AddField` without `null=True`/`db_default` (blocker); `RemoveField`/`DeleteModel`; `RenameField`/`RenameModel`; `AlterField`; `AddIndex`/`AddConstraint` (PostgreSQL); `RunSQL` bodies |
| Alembic | `alembic/` or `*/versions/*.py` | `add_column(nullable=False)` without `server_default`; `drop_*`; renames; `alter_column(nullable=False / type_)`; `create_index` without `postgresql_concurrently`; `create_foreign_key`; `op.execute` SQL |
| Rails | `db/migrate/*.rb` | `add_column null: false` without `default:`; `remove_column`/`drop_table`; renames; `change_column_null`; `change_column`; `add_index` without `algorithm: :concurrently`; `add_foreign_key` without `validate: false` |
| Prisma schema | `schema.prisma` | Required scalar field added to an existing model without `@default` |
| Liquibase | `*changelog*` / `*liquibase*` XML, YAML, JSON | `addColumn` with `nullable: false` and no default; `dropColumn`/`dropTable`; renames; `addNotNullConstraint`; `modifyDataType` |

Lock rules in Django, Alembic, Rails and Liquibase (concurrent indexes, `NOT VALID` constraints, and
`NOT NULL` as a blocker) only apply to PostgreSQL. For other dialects, making a column `NOT NULL` is a
`fix`, and the index and constraint rules are skipped.

Limits: ORM checks see only the added lines of a diff. A partial hunk of a Python migration that does
not parse falls back to matching drop/rename calls. Rails `execute <<~SQL` bodies and MongoDB
migrations are not analyzed yet.
