# Why: exposes the Knowledge Brain HTTP API for health checks and hybrid search.

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, Query

from app.config import get_settings
from app.db import init_db
from app.search import ChromaDefaultEmbedder, SearchResult, hybrid_search

_embedder: ChromaDefaultEmbedder | None = None


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global _embedder
    settings = get_settings()
    await init_db(settings.db_path)
    _embedder = ChromaDefaultEmbedder(name=settings.embedding_model)
    yield


app = FastAPI(title="Task 1 - Knowledge Brain", lifespan=lifespan)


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
