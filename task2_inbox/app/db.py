# Why SQLite: simple, zero-config storage for processed emails, drafts, and LLM telemetry.

import asyncio
import sqlite3
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS emails (
    id TEXT PRIMARY KEY,
    sender TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    true_category TEXT,
    category TEXT NOT NULL,
    intent TEXT NOT NULL,
    urgency INTEGER NOT NULL,
    sentiment TEXT NOT NULL,
    needs_kb INTEGER NOT NULL,
    risk TEXT NOT NULL,
    injection_suspected INTEGER NOT NULL,
    processed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    kb_sources TEXT NOT NULL,
    confidence REAL NOT NULL,
    escalate INTEGER NOT NULL,
    prompt_version TEXT NOT NULL,
    latency_ms REAL NOT NULL,
    cost_usd REAL NOT NULL,
    created_at TEXT NOT NULL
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
"""


def _create_tables_sync(db_path: str | Path) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.commit()


async def init_db(db_path: str | Path) -> None:
    await asyncio.to_thread(_create_tables_sync, db_path)
