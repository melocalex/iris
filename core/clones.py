"""Object-only local org clone sync and incremental RAG indexing (never reads worktree secrets)."""
from __future__ import annotations

import subprocess
from pathlib import Path

from . import claude_cli, rag, secrets

INDEXABLE_EXTENSIONS = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".sql", ".go", ".kt", ".java", ".rs", ".md", ".yml", ".yaml"})


def fetch_clone(clone_dir: Path) -> bool:
    """Run a locked `git fetch --prune origin` without touching the working tree."""
    if not (clone_dir / ".git").exists():
        return False
    with claude_cli.clone_lock(clone_dir):
        subprocess.run(
            ["git", "-C", str(clone_dir), "fetch", "--prune", "-q", "origin"],
            check=True,
            capture_output=True,
            timeout=180,
        )
    return True


def list_object_files(clone_dir: Path, ref: str = "HEAD") -> list[str]:
    """List tracked paths straight from the git object store (never reads untracked worktree `.env`)."""
    proc = subprocess.run(
        ["git", "-C", str(clone_dir), "ls-tree", "-r", "--name-only", ref],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def read_object_file(clone_dir: Path, path: str, ref: str = "HEAD") -> str:
    """Read a tracked file directly from the git object database via `git show`."""
    proc = subprocess.run(
        ["git", "-C", str(clone_dir), "show", f"{ref}:{path}"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return proc.stdout


def index_clone_into_rag(
    clone_dir: Path,
    repo_name: str,
    rag_store: rag.HybridRAG,
    *,
    ref: str = "HEAD",
    max_files: int = 300,
    max_chars_per_file: int = 8000,
) -> int:
    """Index tracked non-secret source files directly from git objects into HybridRAG."""
    indexed = 0
    for rel in list_object_files(clone_dir, ref):
        if indexed >= max_files:
            break
        if secrets.is_secret_path(rel):
            continue
        if Path(rel).suffix.lower() not in INDEXABLE_EXTENSIONS:
            continue
        try:
            body = read_object_file(clone_dir, rel, ref)[:max_chars_per_file]
        except Exception:
            continue
        rag_store.upsert(
            repo=repo_name,
            path=rel,
            title=Path(rel).name,
            body=body,
            doc_type="code",
            trust="team",
        )
        indexed += 1
    return indexed
