# Why: tests chunking boundaries, hybrid RRF search, re-indexing cleanup, and deleted-page exclusion
# using a tiny deterministic fake embedder so no model is ever downloaded in tests.

import json
import sqlite3
from pathlib import Path

from app.chunker import chunk_article, estimate_tokens
from app.db import init_db
from app.indexer import index_articles
from app.search import hybrid_search


class FakeEmbedder:
    name = "fake-embedder-v1"

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            lower = text.lower()
            vectors.append([
                float(lower.count("member") + lower.count("add")),
                float(lower.count("billing") + lower.count("invoice")),
                float(lower.count("image") + lower.count("logo")),
                1.0,
            ])
        return vectors


def _seed_article(
    db_path: Path,
    url: str,
    title: str,
    breadcrumb: list[str],
    body_markdown: str,
    content_hash: str,
    page_status: str = "done",
) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO pages (url, content_hash, status)
            VALUES (?, ?, ?)
            ON CONFLICT(url) DO UPDATE SET content_hash = excluded.content_hash, status = excluded.status
            """,
            (url, content_hash, page_status),
        )
        conn.execute(
            """
            INSERT INTO articles (url, kind, title, breadcrumb, body_markdown, content_hash, parsed_at)
            VALUES (?, 'article', ?, ?, ?, ?, '2026-01-01T00:00:00Z')
            ON CONFLICT(url) DO UPDATE SET
                title = excluded.title,
                breadcrumb = excluded.breadcrumb,
                body_markdown = excluded.body_markdown,
                content_hash = excluded.content_hash
            """,
            (url, title, json.dumps(breadcrumb), body_markdown, content_hash),
        )
        conn.commit()


def test_chunking_keeps_headings_and_respects_size() -> None:
    short_chunks = chunk_article(
        page_url="https://example.com/short",
        title="Short Guide",
        breadcrumb=["Basics", "Short Guide"],
        body_markdown="## Overview\n\nJust a short paragraph.",
    )
    assert len(short_chunks) == 1
    assert short_chunks[0].text.startswith("Short Guide > Basics > Short Guide")

    para = " ".join(["word"] * 220)
    list_block = "\n".join(f"- Step {i} with several extra words to keep intact" for i in range(1, 15))
    long_md = f"## First Section\n\n{para}\n\n{para}\n\n## Second Section\n\n{list_block}"

    chunks = chunk_article(
        page_url="https://example.com/long",
        title="Long Guide",
        breadcrumb=["Admin", "Long Guide"],
        body_markdown=long_md,
    )
    assert len(chunks) >= 3
    assert all(ch.text.startswith("Long Guide > Admin > Long Guide") for ch in chunks)
    assert any(ch.heading == "Second Section" for ch in chunks)
    list_chunks = [ch for ch in chunks if "- Step 1 " in ch.text]
    assert len(list_chunks) == 1
    assert "- Step 14 " in list_chunks[0].text
    assert estimate_tokens(chunks[0].text) <= 550


async def test_hybrid_search_finds_known_chunk(tmp_path: Path) -> None:
    db_file = tmp_path / "brain.db"
    chroma_dir = tmp_path / "chroma"
    await init_db(db_file)
    embedder = FakeEmbedder()

    _seed_article(
        db_file,
        "https://example.com/members",
        "How to Add a Member",
        ["Members", "How to Add a Member"],
        "## Adding a Member\n\nClick Members -> Add Member to create a new member account.",
        "hash-1",
    )
    _seed_article(
        db_file,
        "https://example.com/billing",
        "Billing Invoices",
        ["Finance", "Billing Invoices"],
        "## Invoices\n\nDownload monthly billing invoices from the finance tab.",
        "hash-2",
    )

    summary = await index_articles(db_file, chroma_dir, embedder)
    assert summary.indexed == 2
    assert summary.chunks_created == 2

    results = await hybrid_search("how to add a member", db_file, chroma_dir, embedder, k=5)
    assert results
    assert results[0].page_url == "https://example.com/members"
    assert results[0].title == "How to Add a Member"
    assert results[0].breadcrumb == ["Members", "How to Add a Member"]
    assert results[0].score > 0


async def test_reindexing_changed_article_removes_old_chunks(tmp_path: Path) -> None:
    db_file = tmp_path / "brain.db"
    chroma_dir = tmp_path / "chroma"
    await init_db(db_file)
    embedder = FakeEmbedder()
    url = "https://example.com/member-guide"

    _seed_article(
        db_file,
        url,
        "Member Guide",
        ["Members"],
        "## Legacy\n\nOld legacykeyword instruction.",
        "hash-v1",
    )
    await index_articles(db_file, chroma_dir, embedder)

    _seed_article(
        db_file,
        url,
        "Member Guide",
        ["Members"],
        "## Updated\n\nNew freshkeyword instruction.",
        "hash-v2",
    )
    summary = await index_articles(db_file, chroma_dir, embedder)
    assert summary.indexed == 1

    old_results = await hybrid_search("legacykeyword", db_file, chroma_dir, embedder, k=5)
    assert all("legacykeyword" not in r.text for r in old_results)
    with sqlite3.connect(db_file) as conn:
        chunk_rows = conn.execute("SELECT text FROM chunks WHERE page_url = ?", (url,)).fetchall()
        fts_rows = conn.execute("SELECT text FROM chunks_fts WHERE chunks_fts MATCH 'legacykeyword'").fetchall()
    assert len(chunk_rows) == 1
    assert "freshkeyword" in chunk_rows[0][0]
    assert fts_rows == []

    new_results = await hybrid_search("freshkeyword", db_file, chroma_dir, embedder, k=5)
    assert len(new_results) == 1
    assert "freshkeyword" in new_results[0].text


async def test_deleted_pages_never_appear_in_results(tmp_path: Path) -> None:
    db_file = tmp_path / "brain.db"
    chroma_dir = tmp_path / "chroma"
    await init_db(db_file)
    embedder = FakeEmbedder()
    url = "https://example.com/deleted-doc"

    _seed_article(
        db_file,
        url,
        "Deleted Doc",
        ["Archive"],
        "## Secret\n\nThis contains uniquedeletedtoken for testing.",
        "hash-del",
        page_status="done",
    )
    await index_articles(db_file, chroma_dir, embedder)

    with sqlite3.connect(db_file) as conn:
        conn.execute("UPDATE pages SET status = 'deleted' WHERE url = ?", (url,))
        conn.commit()

    results = await hybrid_search("uniquedeletedtoken", db_file, chroma_dir, embedder, k=5)
    assert results == []
