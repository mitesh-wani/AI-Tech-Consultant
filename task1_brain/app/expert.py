# Why: closes the human-in-the-loop gap by indexing expert answers into SQLite, FTS5,
# and Chroma so future /ask queries retrieve them with priority on tied scores.

import asyncio
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field

from app.search import Embedder, get_chroma_collection


class ExpertTaskOut(BaseModel):
    id: int
    question: str
    status: str
    answer: str | None = None
    created_at: str


class ExpertAnswerRequest(BaseModel):
    answer: str = Field(..., min_length=1, max_length=4000)


class ExpertAnswerResponse(BaseModel):
    id: int
    status: str
    chunk_id: int


def _list_tasks_sync(db_path: str | Path, status: str = "open") -> list[ExpertTaskOut]:
    with sqlite3.connect(db_path) as conn:
        if status == "all":
            rows = conn.execute(
                "SELECT id, question, status, answer, created_at FROM expert_tasks ORDER BY id DESC"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, question, status, answer, created_at FROM expert_tasks WHERE status = ? ORDER BY id",
                (status,),
            ).fetchall()
    return [
        ExpertTaskOut(id=r[0], question=r[1], status=r[2], answer=r[3], created_at=r[4])
        for r in rows
    ]


async def list_open_expert_tasks(db_path: str | Path, status: str = "open") -> list[ExpertTaskOut]:
    return await asyncio.to_thread(_list_tasks_sync, db_path, status)


def _save_expert_answer_sync(
    task_id: int,
    answer: str,
    db_path: str | Path,
    chroma_dir: str | Path,
    embedder: Embedder,
) -> ExpertAnswerResponse:
    created_at = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT question FROM expert_tasks WHERE id = ?",
            (task_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Expert task {task_id} not found")
        question = row[0]
        page_url = f"expert://task/{task_id}"
        chunk_text = f"Expert Answer > {question}\n\n{answer.strip()}"

        cur = conn.execute(
            """
            INSERT INTO chunks (
                page_url, kind, heading, text, image_url, position,
                embedding_model, chunker_version, content_hash, created_at
            )
            VALUES (?, 'expert', ?, ?, NULL, 0, ?, 'expert', NULL, ?)
            """,
            (page_url, question, chunk_text, embedder.name, created_at),
        )
        chunk_id = int(cur.lastrowid)  # type: ignore[arg-type]
        conn.execute(
            "INSERT INTO chunks_fts (chunk_id, text) VALUES (?, ?)",
            (chunk_id, chunk_text),
        )
        conn.execute(
            "UPDATE expert_tasks SET status = 'answered', answer = ? WHERE id = ?",
            (answer.strip(), task_id),
        )
        conn.commit()

    vector = embedder.embed([chunk_text])[0]
    collection = get_chroma_collection(chroma_dir)
    collection.upsert(
        ids=[str(chunk_id)],
        embeddings=[vector],
        documents=[chunk_text],
        metadatas=[{"page_url": page_url, "heading": question}],
    )
    return ExpertAnswerResponse(id=task_id, status="answered", chunk_id=chunk_id)


async def answer_expert_task(
    task_id: int,
    answer: str,
    db_path: str | Path,
    chroma_dir: str | Path,
    embedder: Embedder,
) -> ExpertAnswerResponse:
    return await asyncio.to_thread(
        _save_expert_answer_sync, task_id, answer, db_path, chroma_dir, embedder
    )
