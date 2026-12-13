# Why: exposes the Knowledge Brain HTTP API for search, /ask, background refresh, and expert loop.

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse

from app.ask import AskRequest, AskResponse, answer_question
from app.config import get_settings
from app.db import init_db
from app.expert import (
    ExpertAnswerRequest,
    ExpertAnswerResponse,
    ExpertTaskOut,
    answer_expert_task,
    list_open_expert_tasks,
)
from app.refresh import run_refresh_job
from app.search import ChromaDefaultEmbedder, SearchResult, hybrid_search
from app.ui import CHAT_HTML, EXPERTS_HTML

_embedder: ChromaDefaultEmbedder | None = None
_background_tasks: set[asyncio.Task[object]] = set()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global _embedder
    settings = get_settings()
    await init_db(settings.db_path)
    _embedder = ChromaDefaultEmbedder(name=settings.embedding_model)

    scheduler = None
    try:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler
        from apscheduler.triggers.cron import CronTrigger

        scheduler = AsyncIOScheduler()
        scheduler.add_job(
            run_refresh_job,
            CronTrigger(hour=settings.refresh_hour, minute=settings.refresh_minute),
        )
        scheduler.start()
    except ImportError:
        scheduler = None

    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.shutdown(wait=False)


app = FastAPI(title="Task 1 - Knowledge Brain", lifespan=lifespan)


@app.get("/", response_class=HTMLResponse)
async def chat_page() -> str:
    return CHAT_HTML


@app.get("/experts", response_class=HTMLResponse)
async def experts_page() -> str:
    return EXPERTS_HTML


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/search", response_model=list[SearchResult])
async def search(
    q: str = Query(..., min_length=1),
    k: int = Query(default=5, ge=1, le=50),
) -> list[SearchResult]:
    settings = get_settings()
    embedder = _embedder or ChromaDefaultEmbedder(name=settings.embedding_model)
    return await hybrid_search(
        query=q,
        db_path=settings.db_path,
        chroma_dir=settings.chroma_dir,
        embedder=embedder,
        k=k,
    )


@app.post("/ask", response_model=AskResponse)
async def ask(payload: AskRequest) -> AskResponse:
    settings = get_settings()
    embedder = _embedder or ChromaDefaultEmbedder(name=settings.embedding_model)
    return await answer_question(
        question=payload.question,
        embedder=embedder,
        settings=settings,
    )


@app.post("/ingest/refresh")
async def ingest_refresh() -> dict[str, str]:
    task = asyncio.create_task(run_refresh_job())
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return {"status": "scheduled"}


@app.get("/expert-tasks", response_model=list[ExpertTaskOut])
async def get_expert_tasks(status: str = Query(default="open")) -> list[ExpertTaskOut]:
    settings = get_settings()
    return await list_open_expert_tasks(settings.db_path, status=status)


@app.post("/expert-tasks/{task_id}/answer", response_model=ExpertAnswerResponse)
async def post_expert_answer(task_id: int, payload: ExpertAnswerRequest) -> ExpertAnswerResponse:
    settings = get_settings()
    embedder = _embedder or ChromaDefaultEmbedder(name=settings.embedding_model)
    try:
        return await answer_expert_task(
            task_id=task_id,
            answer=payload.answer,
            db_path=settings.db_path,
            chroma_dir=settings.chroma_dir,
            embedder=embedder,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
