# Why: exposes the Task 2 Inbox HTTP API for health checks and email processing.

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI

from app.config import get_settings
from app.db import init_db
from app.pipeline import process_email
from app.schemas import EmailInput, ProcessedEmail


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    await init_db(settings.db_path)
    yield


app = FastAPI(title="Task 2 - Inbox Triage", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/process-email", response_model=ProcessedEmail)
async def process_email_endpoint(email: EmailInput) -> ProcessedEmail:
    settings = get_settings()
    return await process_email(email, settings=settings)
