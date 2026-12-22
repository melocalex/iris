"""ORM / migration-tool analyzers: Django, Alembic, Rails, Prisma schema, Liquibase changelogs.

Plain-SQL tools (Flyway `V1__x.sql`, Prisma `migration.sql`, Liquibase `sqlFile`) go through the SQL
analyzer directly. These analyzers apply the same expand-contract rules to each tool's operations;
index/constraint lock rules only fire for PostgreSQL (the default when no dialect is configured).
"""
from __future__ import annotations

import ast
import re

from .python_analyzer import PARSE_ERRORS
from .sql_analyzer import analyze_sql_migration
from .sql_dialects import DEFAULT_DIALECT, normalize_dialect

DROP_MSG = "Dropping a column/table in a single migration breaks older running replicas; use expand-contract."
RENAME_MSG = "Renaming a column or table breaks older replicas during rolling deploy."
NOT_NULL_MSG = "Adds a NOT NULL column without a database DEFAULT; older replicas' INSERTs fail during rollout."
SET_NOT_NULL_MSG = "Making an existing column NOT NULL locks the table and fails older replicas that still write NULL."
TYPE_MSG = "Changing a column type can rewrite/lock the table on hot tables."


def migration_kind(path: str) -> str | None:
    """Return the migration tool a file belongs to, or None."""
    low = path.lower()
    name = low.rsplit("/", 1)[-1]
    if low.endswith(".py") and name != "__init__.py" and re.search(r"(?:^|/)(?:migrations|versions|alembic)/", low):
        return "python"
    if low.endswith(".rb") and re.search(r"(?:^|/)db/migrate/", low):
        return "rails"
    if name == "schema.prisma":
        return "prisma"
    if low.endswith((".xml", ".yaml", ".yml", ".json")) and re.search(r"changelog|liquibase", low):
        return "liquibase"
    return None


def _f(path: str, severity: str, message: str, tool: str) -> dict[str, str]:
    return {"severity": severity, "category": "integrity", "path": path, "message": f"[{tool}] {message}"}


# ------------------------------------------------------------------ Django + Alembic (Python AST)


def _call_name(node: ast.Call) -> tuple[str, str]:
    func = node.func
    if isinstance(func, ast.Attribute):
        owner = func.value.id if isinstance(func.value, ast.Name) else ""
        return owner, func.attr
    if isinstance(func, ast.Name):
        return "", func.id
    return "", ""


def _kw(node: ast.Call, name: str) -> ast.expr | None:
    return next((k.value for k in node.keywords if k.arg == name), None)


def _is_const(node: ast.expr | None, value: object) -> bool:
    return isinstance(node, ast.Constant) and node.value is value


def _sql_strings(node: ast.Call) -> list[str]:
    args = list(node.args[:1]) or [k.value for k in node.keywords if k.arg in ("sql", "sqltext")]
    out: list[str] = []
    for arg in args:
        items = arg.elts if isinstance(arg, (ast.List, ast.Tuple)) else [arg]
        out.extend(i.value for i in items if isinstance(i, ast.Constant) and isinstance(i.value, str))
    return out


def _django_rules(path: str, node: ast.Call, op: str, pg: bool, dialect: str) -> list[dict[str, str]]:
    tool = "Django"
    if op in ("RemoveField", "DeleteModel"):
        return [_f(path, "blocker", DROP_MSG, tool)]
    if op in ("RenameField", "RenameModel"):
        return [_f(path, "blocker", RENAME_MSG, tool)]
    if op == "AlterField":
        return [_f(path, "fix", TYPE_MSG + " Ship AlterField behind expand-contract when it changes type or nullability.", tool)]
    if op == "AddField":
        field = _kw(node, "field") or (node.args[2] if len(node.args) > 2 else None)
        if isinstance(field, ast.Call):
            _, ftype = _call_name(field)
            nullable = _is_const(_kw(field, "null"), True)
            if not ftype.endswith("ManyToManyField") and not nullable and _kw(field, "db_default") is None:
                return [_f(path, "blocker", NOT_NULL_MSG + " Use null=True first (or db_default on Django 5+).", tool)]
    if op in ("AddIndex", "AddConstraint") and pg:
        return [_f(path, "fix", "AddIndex/AddConstraint locks writes on PostgreSQL; use AddIndexConcurrently / "
                                "AddConstraintNotValid in a non-atomic migration.", tool)]
    if op == "RunSQL":
        return [f for sql in _sql_strings(node) for f in analyze_sql_migration(path, sql, dialect)]
    return []


def _alembic_rules(path: str, node: ast.Call, op: str, pg: bool, dialect: str) -> list[dict[str, str]]:
    tool = "Alembic"
    if op in ("drop_column", "drop_table"):
        return [_f(path, "blocker", DROP_MSG, tool)]
    if op == "rename_table" or (op == "alter_column" and _kw(node, "new_column_name") is not None):
        return [_f(path, "blocker", RENAME_MSG, tool)]
    if op == "alter_column":
        out = []
        if _is_const(_kw(node, "nullable"), False):
            out.append(_f(path, "blocker" if pg else "fix", SET_NOT_NULL_MSG, tool))
        if _kw(node, "type_") is not None:
            out.append(_f(path, "fix", TYPE_MSG, tool))
        return out
    if op == "add_column":
        col = next((a for a in node.args if isinstance(a, ast.Call) and _call_name(a)[1] == "Column"), None)
        if col is not None and _is_const(_kw(col, "nullable"), False) and _kw(col, "server_default") is None:
            return [_f(path, "blocker", NOT_NULL_MSG + " Add server_default or ship nullable first.", tool)]
    if op == "create_index" and pg and not _is_const(_kw(node, "postgresql_concurrently"), True):
        return [_f(path, "fix", "create_index without postgresql_concurrently=True blocks writes (PostgreSQL).", tool)]
    if op == "create_foreign_key" and pg:
        return [_f(path, "fix", "create_foreign_key validates every row under lock; add it NOT VALID and validate later.", tool)]
    if op == "execute":
        return [f for sql in _sql_strings(node) for f in analyze_sql_migration(path, sql, dialect)]
    return []


_PY_FALLBACK = (
    (re.compile(r"\bmigrations\.(?:RemoveField|DeleteModel)\b|\bop\.drop_(?:column|table)\b"), "blocker", DROP_MSG),
    (re.compile(r"\bmigrations\.Rename(?:Field|Model)\b|\bop\.rename_table\b|\bnew_column_name\s*="), "blocker", RENAME_MSG),
)


def analyze_python_migration(path: str, source: str, dialect: str | None = None) -> list[dict[str, str]]:
    d = normalize_dialect(dialect) or DEFAULT_DIALECT
    pg = d == "postgres"
    try:
        tree = ast.parse(source)
    except PARSE_ERRORS:
        # Partial hunk of an existing file: fall back to whole-token call matching.
        return [
            _f(path, sev, msg, "migration")
            for rx, sev, msg in _PY_FALLBACK
            if rx.search(source)
        ]
    findings: list[dict[str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        owner, op = _call_name(node)
        if owner == "migrations":
            findings.extend(_django_rules(path, node, op, pg, d))
        elif owner == "op":
            findings.extend(_alembic_rules(path, node, op, pg, d))
    return findings


# ------------------------------------------------------------------ Rails


def analyze_rails_migration(path: str, source: str, dialect: str | None = None) -> list[dict[str, str]]:
    pg = (normalize_dialect(dialect) or DEFAULT_DIALECT) == "postgres"
    findings: list[dict[str, str]] = []
    for line in source.splitlines():
        code = line.split("#", 1)[0]
        if re.search(r"\b(?:remove_column|remove_columns|drop_table|remove_reference|remove_belongs_to)\b", code):
            findings.append(_f(path, "blocker", DROP_MSG, "Rails"))
        if re.search(r"\b(?:rename_column|rename_table)\b", code):
            findings.append(_f(path, "blocker", RENAME_MSG, "Rails"))
        if re.search(r"\badd_column\b", code) and re.search(r"\bnull:\s*false\b", code) and "default:" not in code:
            findings.append(_f(path, "blocker", NOT_NULL_MSG, "Rails"))
        if re.search(r"\bchange_column_null\b.*,\s*false\b", code):
            findings.append(_f(path, "blocker" if pg else "fix", SET_NOT_NULL_MSG, "Rails"))
        elif re.search(r"\bchange_column\b", code):
            findings.append(_f(path, "fix", TYPE_MSG, "Rails"))
        if pg and re.search(r"\badd_index\b", code) and not re.search(r"algorithm:\s*:concurrently", code):
            findings.append(_f(path, "fix", "add_index without algorithm: :concurrently blocks writes (PostgreSQL; "
                                            "also needs disable_ddl_transaction!).", "Rails"))
        if pg and re.search(r"\badd_foreign_key\b", code) and not re.search(r"validate:\s*false", code):
            findings.append(_f(path, "fix", "add_foreign_key validates every row under lock; use validate: false, "
                                            "then validate_foreign_key in a later migration.", "Rails"))
    return findings


# ------------------------------------------------------------------ Prisma schema

_PRISMA_SCALARS = frozenset({"String", "Int", "BigInt", "Float", "Decimal", "Boolean", "DateTime", "Json", "Bytes"})
_PRISMA_FIELD_RE = re.compile(r"^\s*(\w+)\s+(\w+)(\[\])?(\?)?(.*)$")


def analyze_prisma_schema(path: str, added: str) -> list[dict[str, str]]:
    """Flag required scalar fields added to an *existing* model, given only added lines."""
    return _prisma_scan(path, [(True, line) for line in added.splitlines()])


def analyze_prisma_diff(path: str, diff_block: str) -> list[dict[str, str]]:
    """Same check on a unified-diff block, using context lines to know which block a field is in.

    State resets at every hunk: a field is only "inside a new model" when that model's header line
    was itself added in the same hunk. Prisma also ends a line at a lone CR; each part keeps the diff prefix.
    """
    lines: list[tuple[bool, str] | None] = []
    for raw in diff_block.split("\n"):
        if raw.startswith("@@"):
            lines.append(None)  # hunk boundary
        elif raw.startswith("+") and not raw.startswith("+++"):
            lines.extend((True, part) for part in raw[1:].split("\r"))
        elif raw.startswith(" "):
            lines.extend((False, part) for part in raw[1:].split("\r"))
    return _prisma_scan(path, lines)


def _prisma_scan(path: str, lines: list[tuple[bool, str] | None]) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    in_new_block = False
    for item in lines:
        if item is None:
            in_new_block = False
            continue
        is_added, line = item
        stripped = line.split("//", 1)[0].strip()
        if re.match(r"^(?:model|enum|type|view|datasource|generator)\s+\w+\s*\{", stripped):
            in_new_block = is_added
            continue
        if stripped.startswith("}"):
            in_new_block = False
            continue
        if not is_added or in_new_block or not stripped or stripped.startswith("@@"):
            continue
        m = _PRISMA_FIELD_RE.match(stripped)
        if not m or m.group(2) not in _PRISMA_SCALARS or m.group(3) or m.group(4):
            continue
        attrs = m.group(5)
        if "@default" in attrs or "@id" in attrs:
            continue
        findings.append(_f(path, "blocker", f"Required field `{m.group(1)}` added to an existing model without @default. "
                                            + NOT_NULL_MSG, "Prisma"))
    return findings


# ------------------------------------------------------------------ Liquibase

_LIQUIBASE_CHANGE_RE = re.compile(
    r"(?<![/\w])(addColumn|dropColumn|dropTable|renameColumn|renameTable|addNotNullConstraint|modifyDataType|"
    r"createTable|createIndex|sql|addForeignKeyConstraint)\b"
)


def analyze_liquibase_changelog(path: str, added: str, dialect: str | None = None) -> list[dict[str, str]]:
    pg = (normalize_dialect(dialect) or DEFAULT_DIALECT) == "postgres"
    findings: list[dict[str, str]] = []
    matches = list(_LIQUIBASE_CHANGE_RE.finditer(added))
    for i, m in enumerate(matches):
        segment = added[m.end(): matches[i + 1].start() if i + 1 < len(matches) else len(added)]
        change = m.group(1)
        if change in ("dropColumn", "dropTable"):
            findings.append(_f(path, "blocker", DROP_MSG, "Liquibase"))
        elif change in ("renameColumn", "renameTable"):
            findings.append(_f(path, "blocker", RENAME_MSG, "Liquibase"))
        elif change == "addNotNullConstraint":
            findings.append(_f(path, "blocker" if pg else "fix", SET_NOT_NULL_MSG, "Liquibase"))
        elif change == "modifyDataType":
            findings.append(_f(path, "fix", TYPE_MSG, "Liquibase"))
        elif change == "addColumn" and re.search(r"nullable\W+false", segment, re.I) and "defaultvalue" not in segment.lower():
            findings.append(_f(path, "blocker", NOT_NULL_MSG, "Liquibase"))
    return findings
