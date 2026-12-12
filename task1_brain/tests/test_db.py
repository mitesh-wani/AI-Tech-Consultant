# Why: verifies that the SQLite schema initializes all required Knowledge Brain tables.

import sqlite3
from pathlib import Path

from app.config import get_settings
from app.db import init_db


def test_settings_db_path_is_absolute() -> None:
    settings = get_settings()
    assert Path(settings.db_path).is_absolute()
    assert Path(settings.data_dir).is_absolute()
    assert Path(settings.chroma_dir).is_absolute()


async def test_create_tables(tmp_path: Path) -> None:
    db_file = tmp_path / "test_brain.db"
    await init_db(db_file)

    with sqlite3.connect(db_file) as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()

    table_names = {row[0] for row in rows}
    assert {"pages", "chunks", "llm_calls", "expert_tasks"}.issubset(table_names)
