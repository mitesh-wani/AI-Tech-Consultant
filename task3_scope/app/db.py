# Why SQLite: simple, zero-config persistence for versioned draft scopes and LLM telemetry.

import asyncio
import sqlite3
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS scopes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    scope_json TEXT NOT NULL,
    proposal_md TEXT NOT NULL,
    result_json TEXT NOT NULL DEFAULT '{}',
    prompt_version TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS change_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_version INTEGER NOT NULL,
    to_version INTEGER NOT NULL,
    report_json TEXT NOT NULL,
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
        cols = {row[1] for row in conn.execute("PRAGMA table_info(scopes)").fetchall()}
        if "result_json" not in cols:
            conn.execute("ALTER TABLE scopes ADD COLUMN result_json TEXT NOT NULL DEFAULT '{}'")
        conn.commit()


async def init_db(db_path: str | Path) -> None:
    await asyncio.to_thread(_create_tables_sync, db_path)
