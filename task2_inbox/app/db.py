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
    rules_version INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    latency_ms REAL NOT NULL,
    cost_usd REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('send_as_is', 'edited', 'wrote_own')),
    final_text TEXT NOT NULL,
    similarity REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind_key TEXT NOT NULL,
    rule TEXT NOT NULL,
    confidence_count INTEGER NOT NULL DEFAULT 1,
    rules_version INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS autosend_state (
    kind_key TEXT PRIMARY KEY,
    auto_send INTEGER NOT NULL DEFAULT 0,
    consecutive_unchanged INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS autosend_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind_key TEXT NOT NULL,
    event TEXT NOT NULL,
    reason TEXT NOT NULL,
    ts TEXT NOT NULL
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
        existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(drafts)").fetchall()}
        for col_name, col_def in (
            ("rules_version", "INTEGER NOT NULL DEFAULT 0"),
            ("status", "TEXT NOT NULL DEFAULT 'pending'"),
        ):
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE drafts ADD COLUMN {col_name} {col_def}")
        conn.commit()


async def init_db(db_path: str | Path) -> None:
    await asyncio.to_thread(_create_tables_sync, db_path)
