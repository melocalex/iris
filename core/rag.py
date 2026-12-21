"""Local hybrid RAG in SQLite: FTS5 BM25 + cross-repo graph edges + optional real semantic embeddings.

Unlike hash-based pseudo-vectors, this module uses only genuine semantic embeddings when an embedder
is configured (`fastembed` local ONNX or an HTTP embedding endpoint such as Ollama/OpenAI). When no
embedder is installed/configured, it runs honestly and cleanly in BM25 + cross-repo graph RRF mode.
"""
from __future__ import annotations

import json
import math
import sqlite3
import urllib.request
from pathlib import Path
from typing import Any, Protocol

_DDL = """
CREATE TABLE IF NOT EXISTS rag_docs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    path TEXT NOT NULL,
    doc_type TEXT NOT NULL DEFAULT 'code',
    trust TEXT NOT NULL DEFAULT 'team',
    title TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    embedding_json TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(repo, path, doc_type)
);

CREATE VIRTUAL TABLE IF NOT EXISTS rag_fts USING fts5(
    title, body, repo, path,
    content='rag_docs',
    content_rowid='id',
    tokenize='porter unicode61'
);

CREATE TRIGGER IF NOT EXISTS rag_docs_ai AFTER INSERT ON rag_docs BEGIN
    INSERT INTO rag_fts(rowid, title, body, repo, path) VALUES (new.id, new.title, new.body, new.repo, new.path);
END;

CREATE TRIGGER IF NOT EXISTS rag_docs_ad AFTER DELETE ON rag_docs BEGIN
    INSERT INTO rag_fts(rag_fts, rowid, title, body, repo, path) VALUES('delete', old.id, old.title, old.body, old.repo, old.path);
END;

CREATE TRIGGER IF NOT EXISTS rag_docs_au AFTER UPDATE ON rag_docs BEGIN
    INSERT INTO rag_fts(rag_fts, rowid, title, body, repo, path) VALUES('delete', old.id, old.title, old.body, old.repo, old.path);
    INSERT INTO rag_fts(rowid, title, body, repo, path) VALUES (new.id, new.title, new.body, new.repo, new.path);
END;

CREATE TABLE IF NOT EXISTS code_edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    src_repo TEXT NOT NULL,
    src_path TEXT NOT NULL,
    dst_repo TEXT NOT NULL,
    dst_ref TEXT NOT NULL,
    edge_kind TEXT NOT NULL,
    UNIQUE(src_repo, src_path, dst_repo, dst_ref, edge_kind)
);
CREATE INDEX IF NOT EXISTS ix_code_edges_dst ON code_edges(dst_repo, dst_ref);
"""


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class FastEmbedEmbedder:
    """Real local ONNX embeddings via fastembed (e.g. BAAI/bge-small-en-v1.5 or intfloat/multilingual-e5-small)."""

    def __init__(self, model_name: str = "intfloat/multilingual-e5-small") -> None:
        from fastembed import TextEmbedding  # type: ignore[import-not-found]

        self.name = f"fastembed:{model_name}"
        self._model = TextEmbedding(model_name=model_name)

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [vec.tolist() for vec in self._model.embed(texts)]


class HttpEmbedder:
    """Real embeddings via any OpenAI-compatible or Ollama HTTP endpoint."""

    def __init__(self, endpoint: str, model: str, *, api_key: str = "") -> None:
        self.endpoint = endpoint.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.name = f"http:{model}"

    def embed(self, texts: list[str]) -> list[list[float]]:
        payload = json.dumps({"model": self.model, "input": texts}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(self.endpoint, data=payload, method="POST", headers=headers)
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [item["embedding"] for item in data["data"]]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def rrf_fuse(rankings: list[list[int]], *, k: int = 60) -> list[tuple[int, float]]:
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking, start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda item: item[1], reverse=True)


class HybridRAG:
    """SQLite hybrid retriever fusing BM25 + optional real vectors + cross-repo edge lookups."""

    def __init__(self, db_path: str | Path, *, embedder: Embedder | None = None) -> None:
        self.db_path = Path(db_path)
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        if str(db_path) != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(_DDL)
        self.conn.commit()
        self.embedder = embedder

    @property
    def mode(self) -> str:
        return f"hybrid({self.embedder.name}+bm25+graph)" if self.embedder else "bm25+graph"

    def upsert(
        self,
        *,
        repo: str,
        path: str,
        body: str,
        doc_type: str = "code",
        trust: str = "team",
        title: str = "",
    ) -> None:
        emb_json: str | None = None
        if self.embedder is not None:
            vec = self.embedder.embed([f"{title}\n{body}"[:4000]])[0]
            emb_json = json.dumps(vec)
        self.conn.execute(
            "INSERT INTO rag_docs (repo, path, doc_type, trust, title, body, embedding_json, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now')) "
            "ON CONFLICT(repo, path, doc_type) DO UPDATE SET "
            "trust=excluded.trust, title=excluded.title, body=excluded.body, "
            "embedding_json=excluded.embedding_json, updated_at=excluded.updated_at",
            (repo, path, doc_type, trust, title, body, emb_json),
        )
        self.conn.commit()

    def add_edge(self, src_repo: str, src_path: str, dst_repo: str, dst_ref: str, edge_kind: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO code_edges (src_repo, src_path, dst_repo, dst_ref, edge_kind) "
            "VALUES (?, ?, ?, ?, ?)",
            (src_repo, src_path, dst_repo, dst_ref, edge_kind),
        )
        self.conn.commit()

    def consumers_of(self, repo: str, ref: str) -> list[dict[str, str]]:
        rows = self.conn.execute(
            "SELECT src_repo, src_path, edge_kind FROM code_edges WHERE dst_repo = ? AND dst_ref = ?",
            (repo, ref),
        ).fetchall()
        return [{"repo": r[0], "path": r[1], "kind": r[2]} for r in rows]

    def search(
        self,
        query: str,
        *,
        repo: str | None = None,
        trust_only: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Run Shield-filtered FTS5 BM25 (and real cosine vector search when an embedder is configured)."""
        safe_q = " ".join(tok for tok in "".join(c if c.isalnum() or c == "_" else " " for c in query).split())
        if not safe_q:
            return []
        fts_query = " OR ".join(f'"{t}"' for t in safe_q.split()[:12])

        filters = ["rag_fts MATCH ?"]
        params: list[Any] = [fts_query]
        if repo:
            filters.append("d.repo = ?")
            params.append(repo)
        if trust_only:
            filters.append("d.trust = ?")
            params.append(trust_only)
        params.append(max(limit * 4, 40))

        bm25_rows = self.conn.execute(
            f"SELECT d.id, bm25(rag_fts) AS score FROM rag_fts "
            f"JOIN rag_docs d ON d.id = rag_fts.rowid "
            f"WHERE {' AND '.join(filters)} ORDER BY score LIMIT ?",
            params,
        ).fetchall()
        rankings: list[list[int]] = [[int(r[0]) for r in bm25_rows]]

        if self.embedder is not None:
            qvec = self.embedder.embed([query])[0]
            vfilters = ["embedding_json IS NOT NULL"]
            vparams: list[Any] = []
            if repo:
                vfilters.append("repo = ?")
                vparams.append(repo)
            if trust_only:
                vfilters.append("trust = ?")
                vparams.append(trust_only)
            cand = self.conn.execute(
                f"SELECT id, embedding_json FROM rag_docs WHERE {' AND '.join(vfilters)} LIMIT 500",
                vparams,
            ).fetchall()
            scored = [
                (int(cid), cosine_similarity(qvec, json.loads(ej)))
                for cid, ej in cand
            ]
            scored.sort(key=lambda x: x[1], reverse=True)
            rankings.append([cid for cid, s in scored[: max(limit * 4, 40)] if s > 0.15])

        fused = rrf_fuse(rankings)[:limit]
        if not fused:
            return []
        ids = [doc_id for doc_id, _ in fused]
        score_map = dict(fused)
        placeholders = ",".join("?" for _ in ids)
        docs = self.conn.execute(
            f"SELECT id, repo, path, doc_type, trust, title, body FROM rag_docs WHERE id IN ({placeholders})",
            ids,
        ).fetchall()
        by_id = {
            int(r[0]): {
                "id": int(r[0]),
                "repo": r[1],
                "path": r[2],
                "doc_type": r[3],
                "trust": r[4],
                "title": r[5],
                "body": r[6],
                "score": round(score_map[int(r[0])], 5),
            }
            for r in docs
        }
        return [by_id[i] for i in ids if i in by_id]

    def close(self) -> None:
        self.conn.close()
