# Why: orchestrates retrieval-gated Claude answering, citation verification, and
# expert_tasks escalation when the knowledge base lacks sufficient coverage.

import asyncio
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.config import BASE_DIR, Settings, get_settings
from app.llm import call_claude
from app.search import Embedder, SearchResult, hybrid_search

PROMPT_VERSION = "v1"
PROMPT_PATH = BASE_DIR / "prompts" / PROMPT_VERSION / "answer.md"
CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


class Citation(BaseModel):
    page_url: str
    title: str


class ImageRef(BaseModel):
    image_url: str
    caption: str


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)

    @field_validator("question", mode="before")
    @classmethod
    def clean_question(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("question must be a string")
        cleaned = CONTROL_CHARS_RE.sub(" ", value).strip()
        if not cleaned:
            raise ValueError("question must not be empty")
        return cleaned


class LLMAnswerOutput(BaseModel):
    answer: str
    can_answer: bool
    confidence: float = Field(ge=0.0, le=1.0)
    citations: list[Citation] = Field(default_factory=list)


class AskResponse(BaseModel):
    answer: str
    can_answer: bool
    confidence: float = Field(ge=0.0, le=1.0)
    citations: list[Citation]
    images: list[ImageRef] = Field(default_factory=list)
    prompt_version: str
    cost_usd: float
    latency_ms: float
    expert_task_id: int | None = None


def sanitize_question(question: str) -> str:
    return CONTROL_CHARS_RE.sub(" ", question).strip()[:500]


def _create_expert_task_sync(db_path: str | Path, question: str) -> int:
    created_at = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO expert_tasks (question, status, answer, created_at)
            VALUES (?, 'open', NULL, ?)
            """,
            (question, created_at),
        )
        conn.commit()
        return int(cur.lastrowid)  # type: ignore[arg-type]


def _format_user_prompt(question: str, chunks: list[SearchResult]) -> str:
    chunk_blocks = [
        (
            f"[Chunk {idx}]\n"
            f"page_url: {c.page_url}\n"
            f"title: {c.title}\n"
            f"breadcrumb: {' > '.join(c.breadcrumb)}\n"
            f"content:\n{c.text}"
        )
        for idx, c in enumerate(chunks, start=1)
    ]
    joined_chunks = "\n\n---\n\n".join(chunk_blocks)
    return f"<chunks>\n{joined_chunks}\n</chunks>\n\n<question>\n{question}\n</question>"


def _filter_citations(citations: list[Citation], retrieved: list[SearchResult]) -> list[Citation]:
    allowed = {r.page_url: r.title for r in retrieved}
    kept: list[Citation] = []
    seen: set[str] = set()
    for cit in citations:
        if cit.page_url in allowed and cit.page_url not in seen:
            seen.add(cit.page_url)
            kept.append(Citation(page_url=cit.page_url, title=cit.title or allowed[cit.page_url]))
    return kept


def _fetch_matching_images_sync(
    db_path: str | Path,
    page_urls: list[str],
    limit: int = 2,
) -> list[ImageRef]:
    if not page_urls:
        return []
    placeholders = ",".join("?" for _ in page_urls)
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT image_url, caption
            FROM images
            WHERE page_url IN ({placeholders})
              AND caption IS NOT NULL
              AND caption != ''
            ORDER BY position ASC, id ASC
            LIMIT ?
            """,
            (*page_urls, limit),
        ).fetchall()
    return [ImageRef(image_url=r[0], caption=r[1]) for r in rows]


async def answer_question(
    question: str,
    embedder: Embedder,
    settings: Settings | None = None,
    claude_client: Any | None = None,
) -> AskResponse:
    cfg = settings or get_settings()
    clean_q = sanitize_question(question)
    started = time.monotonic()

    retrieved = await hybrid_search(
        query=clean_q,
        db_path=cfg.db_path,
        chroma_dir=cfg.chroma_dir,
        embedder=embedder,
        k=6,
    )
    best_score = retrieved[0].score if retrieved else 0.0

    if not retrieved or best_score < cfg.min_retrieval_score:
        expert_id = await asyncio.to_thread(_create_expert_task_sync, cfg.db_path, clean_q)
        elapsed_ms = round((time.monotonic() - started) * 1000, 2)
        return AskResponse(
            answer="I don't have enough information in the knowledge base to answer that.",
            can_answer=False,
            confidence=0.0,
            citations=[],
            images=[],
            prompt_version=PROMPT_VERSION,
            cost_usd=0.0,
            latency_ms=elapsed_ms,
            expert_task_id=expert_id,
        )

    system_prompt = PROMPT_PATH.read_text(encoding="utf-8")
    user_message = _format_user_prompt(clean_q, retrieved)

    llm_out, meta = await call_claude(
        task="answer",
        model=cfg.answer_model,
        system=system_prompt,
        messages=[{"role": "user", "content": user_message}],
        output_model=LLMAnswerOutput,
        prompt_version=PROMPT_VERSION,
        db_path=cfg.db_path,
        client=claude_client,
        settings=cfg,
    )

    valid_citations = _filter_citations(llm_out.citations, retrieved)
    expert_id: int | None = None
    matched_images: list[ImageRef] = []
    if not llm_out.can_answer:
        expert_id = await asyncio.to_thread(_create_expert_task_sync, cfg.db_path, clean_q)
        valid_citations = []
    else:
        cited_urls = [c.page_url for c in valid_citations] or [r.page_url for r in retrieved]
        matched_images = await asyncio.to_thread(_fetch_matching_images_sync, cfg.db_path, cited_urls, 2)

    return AskResponse(
        answer=llm_out.answer,
        can_answer=llm_out.can_answer,
        confidence=llm_out.confidence,
        citations=valid_citations,
        images=matched_images,
        prompt_version=meta.prompt_version,
        cost_usd=meta.cost_usd,
        latency_ms=meta.latency_ms,
        expert_task_id=expert_id,
    )
