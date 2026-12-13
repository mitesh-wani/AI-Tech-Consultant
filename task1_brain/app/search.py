# Why: combines Chroma vector similarity and SQLite FTS5 keyword matching via RRF
# behind a swappable Embedder interface so embedding models can be compared in evals.

import asyncio
import json
import re
import sqlite3
from pathlib import Path
from typing import Protocol

import chromadb
from chromadb.utils.embedding_functions import DefaultEmbeddingFunction
from pydantic import BaseModel

COLLECTION_NAME = "kb_chunks"


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class ChromaDefaultEmbedder:
    """Local, zero-cost Chroma default embedding function."""

    def __init__(self, name: str = "chroma-default") -> None:
        self.name = name
        self._fn = DefaultEmbeddingFunction()

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self._fn(texts)
        return [[float(x) for x in vec] for vec in vectors]


class SearchResult(BaseModel):
    page_url: str
    title: str
    breadcrumb: list[str]
    text: str
    score: float


def get_chroma_collection(chroma_dir: str | Path) -> chromadb.Collection:
    Path(chroma_dir).mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=str(chroma_dir))
    return client.get_or_create_collection(
        name=COLLECTION_NAME,
        metadata={"hnsw:space": "cosine"},
    )


def _fts_query_string(query: str) -> str:
    tokens = re.findall(r"\w+", query)
    if not tokens:
        return ""
    return " OR ".join(f'"{t}"' for t in tokens)


def _fts_search_sync(db_path: str | Path, query: str, limit: int) -> list[int]:
    fts_q = _fts_query_string(query)
    if not fts_q:
        return []
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT c.id
            FROM chunks_fts f
            JOIN chunks c ON c.id = f.chunk_id
            LEFT JOIN pages p ON p.url = c.page_url
            WHERE chunks_fts MATCH ?
              AND COALESCE(p.status, '') != 'deleted'
            ORDER BY bm25(chunks_fts)
            LIMIT ?
            """,
            (fts_q, limit),
        ).fetchall()
    return [int(row[0]) for row in rows]


def _vector_search_sync(
    chroma_dir: str | Path,
    embedder: Embedder,
    query: str,
    limit: int,
) -> list[int]:
    collection = get_chroma_collection(chroma_dir)
    if collection.count() == 0:
        return []
    n_results = min(limit, collection.count())
    query_vec = embedder.embed([query])[0]
    res = collection.query(query_embeddings=[query_vec], n_results=n_results)
    ids = res.get("ids") or [[]]
    return [int(cid) for cid in ids[0]]


def _fetch_chunk_details_sync(
    db_path: str | Path,
    chunk_ids: list[int],
) -> dict[int, tuple[str, str, list[str], str, str]]:
    if not chunk_ids:
        return {}
    placeholders = ",".join("?" for _ in chunk_ids)
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT
                c.id,
                c.page_url,
                COALESCE(a.title, CASE WHEN c.kind = 'expert' THEN 'Expert Answer' ELSE '' END),
                COALESCE(a.breadcrumb, '[]'),
                c.text,
                c.kind
            FROM chunks c
            LEFT JOIN articles a ON a.url = c.page_url
            LEFT JOIN pages p ON p.url = c.page_url
            WHERE c.id IN ({placeholders})
              AND COALESCE(p.status, '') != 'deleted'
            """,
            chunk_ids,
        ).fetchall()

    details: dict[int, tuple[str, str, list[str], str, str]] = {}
    for cid, page_url, title, raw_bc, text, kind in rows:
        try:
            breadcrumb = json.loads(raw_bc)
        except json.JSONDecodeError:
            breadcrumb = []
        details[int(cid)] = (page_url, title, breadcrumb, text, kind)
    return details


async def hybrid_search(
    query: str,
    db_path: str | Path,
    chroma_dir: str | Path,
    embedder: Embedder,
    k: int = 5,
    rrf_k: int = 60,
) -> list[SearchResult]:
    if not query.strip():
        return []

    candidate_limit = max(k * 4, 20)
    vec_ids, fts_ids = await asyncio.gather(
        asyncio.to_thread(_vector_search_sync, chroma_dir, embedder, query, candidate_limit),
        asyncio.to_thread(_fts_search_sync, db_path, query, candidate_limit),
    )

    scores: dict[int, float] = {}
    for rank, cid in enumerate(vec_ids, start=1):
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)
    for rank, cid in enumerate(fts_ids, start=1):
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)

    if not scores:
        return []

    details = await asyncio.to_thread(_fetch_chunk_details_sync, db_path, list(scores.keys()))
    # Expert chunks rank above normal chunks when RRF scores tie.
    ranked_ids = sorted(
        (cid for cid in scores if cid in details),
        key=lambda cid: (round(scores[cid], 6), 1 if details[cid][4] == "expert" else 0),
        reverse=True,
    )

    results: list[SearchResult] = []
    for cid in ranked_ids[:k]:
        page_url, title, breadcrumb, text, _ = details[cid]
        results.append(
            SearchResult(
                page_url=page_url,
                title=title,
                breadcrumb=breadcrumb,
                text=text,
                score=round(scores[cid], 6),
            )
        )

    return results
