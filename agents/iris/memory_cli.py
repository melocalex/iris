"""Portable SQLite memory backup, integrity verification, and SHA-256 helper CLI."""
from __future__ import annotations

import argparse
import hashlib
import sqlite3
from pathlib import Path

from core.db import backup_db


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_db(path: Path) -> bool:
    conn = sqlite3.connect(str(path))
    try:
        res = conn.execute("PRAGMA integrity_check").fetchone()
        return bool(res and res[0] == "ok")
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="iris-memory", description="Backup and verify Iris SQLite memory")
    parser.add_argument("db", type=Path, help="Path to SQLite database")
    parser.add_argument("--reason", default="manual", help="Backup label")
    args = parser.parse_args(argv)
    dest = backup_db(args.db, reason=args.reason)
    if not dest:
        print(f"Database not found: {args.db}")
        return 1
    ok = verify_db(dest)
    print(f"Backup: {dest}\nIntegrity: {'ok' if ok else 'FAILED'}\nSHA-256: {sha256_file(dest)}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
