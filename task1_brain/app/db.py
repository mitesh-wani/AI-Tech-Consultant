# Why SQLite: simple, one-command friendly, resumable state.

import asyncio
import sqlite3
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS pages (
    url TEXT PRIMARY KEY,
    lastmod TEXT,
    content_hash TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'done', 'failed', 'deleted')),
    title TEXT,
    breadcrumb TEXT,
    last_fetched TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    page_url TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('text', 'image', 'expert')),
    heading TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    image_url TEXT,
    position INTEGER NOT NULL DEFAULT 0,
    embedding_model TEXT NOT NULL DEFAULT '',
    chunker_version TEXT NOT NULL DEFAULT '',
    content_hash TEXT,
    created_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    chunk_id UNINDEXED,
    text
);

CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cost_usd REAL NOT NULL,
    latency_ms REAL NOT NULL,
    prompt_version TEXT NOT NULL,
    ts TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS expert_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    answer TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS articles (
    url TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    breadcrumb TEXT NOT NULL,
    body_markdown TEXT NOT NULL,
    content_hash TEXT,
    parsed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    page_url TEXT NOT NULL,
    image_url TEXT NOT NULL,
    alt TEXT NOT NULL,
    position INTEGER NOT NULL,
    local_path TEXT,
    caption TEXT
);
"""


def _create_tables_sync(db_path: str | Path) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        existing_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(chunks)").fetchall()
        }
        migrations = [
            ("heading", "TEXT NOT NULL DEFAULT ''"),
            ("position", "INTEGER NOT NULL DEFAULT 0"),
            ("embedding_model", "TEXT NOT NULL DEFAULT ''"),
            ("chunker_version", "TEXT NOT NULL DEFAULT ''"),
            ("content_hash", "TEXT"),
        ]
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE chunks ADD COLUMN {col_name} {col_def}")
        conn.commit()


async def init_db(db_path: str | Path) -> None:
    await asyncio.to_thread(_create_tables_sync, db_path)
