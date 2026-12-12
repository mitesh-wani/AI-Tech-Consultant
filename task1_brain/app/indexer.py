# Why: keeps SQLite chunks, FTS5, and ChromaDB in sync with parsed articles,
# skipping unchanged content_hash pages and cleanly replacing changed ones.

import argparse
import asyncio
import json
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.chunker import CHUNKER_VERSION, Chunk, chunk_article
from app.config import get_settings
from app.db import init_db
from app.search import ChromaDefaultEmbedder, Embedder, get_chroma_collection


@dataclass
class IndexSummary:
    indexed: int = 0
    skipped: int = 0
    chunks_created: int = 0
    seconds: float = 0.0


def _get_articles_sync(
    db_path: str | Path,
    limit: int | None,
) -> list[tuple[str, str, str, str, str | None]]:
    sql = """
        SELECT a.url, a.title, a.breadcrumb, a.body_markdown, a.content_hash
        FROM articles a
        LEFT JOIN pages p ON p.url = a.url
        WHERE a.kind = 'article'
          AND COALESCE(p.status, '') != 'deleted'
        ORDER BY a.url
    """
    params: tuple[int, ...] = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (limit,)
    with sqlite3.connect(db_path) as conn:
        return conn.execute(sql, params).fetchall()


def _get_existing_chunk_meta_sync(
    db_path: str | Path,
    page_url: str,
) -> list[tuple[int, str | None, str, str]]:
    with sqlite3.connect(db_path) as conn:
        return conn.execute(
            "SELECT id, content_hash, embedding_model, chunker_version FROM chunks WHERE page_url = ?",
            (page_url,),
        ).fetchall()


def _delete_old_chunks_sync(
    db_path: str | Path,
    chroma_dir: str | Path,
    page_url: str,
    old_ids: list[int],
) -> None:
    if not old_ids:
        return
    placeholders = ",".join("?" for _ in old_ids)
    with sqlite3.connect(db_path) as conn:
        conn.execute(f"DELETE FROM chunks_fts WHERE chunk_id IN ({placeholders})", old_ids)
        conn.execute("DELETE FROM chunks WHERE page_url = ?", (page_url,))
        conn.commit()
    collection = get_chroma_collection(chroma_dir)
    collection.delete(ids=[str(cid) for cid in old_ids])


def _insert_chunks_sync(
    db_path: str | Path,
    chroma_dir: str | Path,
    embedder: Embedder,
    chunks: list[Chunk],
    content_hash: str | None,
) -> int:
    if not chunks:
        return 0
    created_at = datetime.now(timezone.utc).isoformat()
    inserted_ids: list[int] = []

    with sqlite3.connect(db_path) as conn:
        for ch in chunks:
            cur = conn.execute(
                """
                INSERT INTO chunks (
                    page_url, kind, heading, text, image_url, position,
                    embedding_model, chunker_version, content_hash, created_at
                )
                VALUES (?, 'text', ?, ?, NULL, ?, ?, ?, ?, ?)
                """,
                (
                    ch.page_url,
                    ch.heading,
                    ch.text,
                    ch.position,
                    embedder.name,
                    CHUNKER_VERSION,
                    content_hash,
                    created_at,
                ),
            )
            cid = int(cur.lastrowid)  # type: ignore[arg-type]
            inserted_ids.append(cid)
            conn.execute(
                "INSERT INTO chunks_fts (chunk_id, text) VALUES (?, ?)",
                (cid, ch.text),
            )
        conn.commit()

    texts = [ch.text for ch in chunks]
    vectors = embedder.embed(texts)
    collection = get_chroma_collection(chroma_dir)
    collection.upsert(
        ids=[str(cid) for cid in inserted_ids],
        embeddings=vectors,
        documents=texts,
        metadatas=[{"page_url": ch.page_url, "heading": ch.heading} for ch in chunks],
    )
    return len(inserted_ids)


async def index_articles(
    db_path: str | Path,
    chroma_dir: str | Path,
    embedder: Embedder,
    limit: int | None = None,
) -> IndexSummary:
    started = time.monotonic()
    summary = IndexSummary()
    articles = await asyncio.to_thread(_get_articles_sync, db_path, limit)
    total = len(articles)

    for idx, (url, title, raw_bc, body_md, content_hash) in enumerate(articles, start=1):
        if idx % 100 == 0:
            print(f"indexed {idx}/{total}", flush=True)
        existing = await asyncio.to_thread(_get_existing_chunk_meta_sync, db_path, url)
        if existing and all(
            row[1] == content_hash
            and row[2] == embedder.name
            and row[3] == CHUNKER_VERSION
            for row in existing
        ):
            summary.skipped += 1
            continue

        old_ids = [int(row[0]) for row in existing]
        if old_ids:
            await asyncio.to_thread(_delete_old_chunks_sync, db_path, chroma_dir, url, old_ids)

        try:
            breadcrumb = json.loads(raw_bc)
        except json.JSONDecodeError:
            breadcrumb = []

        chunks = chunk_article(url, title, breadcrumb, body_md)
        created = await asyncio.to_thread(
            _insert_chunks_sync, db_path, chroma_dir, embedder, chunks, content_hash
        )
        summary.indexed += 1
        summary.chunks_created += created

    summary.seconds = time.monotonic() - started
    return summary


async def run_cli(limit: int | None) -> IndexSummary:
    settings = get_settings()
    await init_db(settings.db_path)
    embedder = ChromaDefaultEmbedder(name=settings.embedding_model)
    summary = await index_articles(
        db_path=settings.db_path,
        chroma_dir=settings.chroma_dir,
        embedder=embedder,
        limit=limit,
    )
    print(
        f"Summary: indexed={summary.indexed} skipped={summary.skipped} "
        f"chunks_created={summary.chunks_created} seconds={summary.seconds:.2f}"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Chunk and index articles for Task 1 Knowledge Brain")
    parser.add_argument("--limit", type=int, default=None, help="Max articles to index")
    args = parser.parse_args()
    asyncio.run(run_cli(args.limit))


if __name__ == "__main__":
    main()
