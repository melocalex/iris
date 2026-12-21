"""Structural Stage 0 analyzers (multi-dialect SQL, ORM migrations, Python AST, JS/TS brace scanner)."""

from .js_ts_analyzer import analyze_js_ts_source
from .migration_analyzer import (
    analyze_liquibase_changelog,
    analyze_prisma_diff,
    analyze_prisma_schema,
    analyze_python_migration,
    analyze_rails_migration,
    migration_kind,
)
from .python_analyzer import analyze_python_source
from .sql_analyzer import analyze_sql_migration, split_sql_statements
from .sql_dialects import DIALECTS, detect_dialect, normalize_dialect

__all__ = [
    "DIALECTS",
    "analyze_js_ts_source",
    "analyze_liquibase_changelog",
    "analyze_prisma_diff",
    "analyze_prisma_schema",
    "analyze_python_migration",
    "analyze_python_source",
    "analyze_rails_migration",
    "analyze_sql_migration",
    "detect_dialect",
    "migration_kind",
    "normalize_dialect",
    "split_sql_statements",
]
