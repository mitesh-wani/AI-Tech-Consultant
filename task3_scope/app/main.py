# Why: exposes the Task 3 Scoping HTTP API, plain HTML UI (/ and /changes),
# approval-gated proposal downloads, and v1->v2 diffing on port 8030.

import asyncio
import json
import sqlite3
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel

from app.config import get_settings
from app.db import init_db
from app.diff import ChangeReport, diff_scope
from app.run import run_scope
from app.schemas import Scope, ScopeResult
from app.ui import CHANGES_HTML, SCOPE_HTML


class ScopeRequest(BaseModel):
    files: list[str]


class UploadedTranscript(BaseModel):
    name: str
    content: str


class UploadScopeRequest(BaseModel):
    files: list[UploadedTranscript]


class DiffRequest(BaseModel):
    transcript: str


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    await init_db(settings.db_path)
    yield


app = FastAPI(title="Task 3 - Project Scoping", lifespan=lifespan)


def _get_latest_scope_sync(db_path: str | Path) -> dict[str, Any]:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT version, status, scope_json, proposal_md, result_json FROM scopes ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if row is None:
        return {"scope": None}
    scope = json.loads(row[2])
    scope["status"] = row[1]
    extra = json.loads(row[4] or "{}")
    return {
        "scope": scope,
        "proposal_md": row[3],
        "questions": extra.get("questions", []),
        "config_checks": extra.get("config_checks", []),
        "review_flags": extra.get("review_flags", []),
    }


def _get_scope_by_version_sync(db_path: str | Path, version: int) -> tuple[str, Scope, str] | None:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT status, scope_json, proposal_md FROM scopes WHERE version = ? ORDER BY id DESC LIMIT 1",
            (version,),
        ).fetchone()
    if row is None:
        return None
    return row[0], Scope.model_validate_json(row[1]), row[2]


def _approve_scope_sync(db_path: str | Path, version: int) -> bool:
    with sqlite3.connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE scopes SET status = 'approved' WHERE version = ?",
            (version,),
        )
        conn.commit()
        return cur.rowcount > 0


def _get_latest_change_report_sync(db_path: str | Path) -> dict[str, Any]:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT report_json FROM change_reports ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if row is None:
        return {}
    return json.loads(row[0])


@app.get("/", response_class=HTMLResponse)
async def scope_page() -> str:
    return SCOPE_HTML


@app.get("/changes", response_class=HTMLResponse)
async def changes_page() -> str:
    return CHANGES_HTML


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/scope", response_model=ScopeResult)
async def create_scope(payload: ScopeRequest) -> ScopeResult:
    settings = get_settings()
    return await run_scope(payload.files, settings=settings)


@app.post("/scope/upload", response_model=ScopeResult)
async def upload_and_scope(payload: UploadScopeRequest) -> ScopeResult:
    settings = get_settings()
    with tempfile.TemporaryDirectory() as tmp:
        paths: list[Path] = []
        for idx, item in enumerate(payload.files):
            p = Path(tmp) / f"{idx}_{Path(item.name).name}"
            p.write_text(item.content, encoding="utf-8")
            paths.append(p)
        return await run_scope(paths, settings=settings)


@app.get("/scopes/latest")
async def get_latest_scope() -> dict[str, Any]:
    settings = get_settings()
    await init_db(settings.db_path)
    return await asyncio.to_thread(_get_latest_scope_sync, settings.db_path)


@app.post("/scopes/{version}/approve")
async def approve_scope(version: int) -> dict[str, str]:
    settings = get_settings()
    ok = await asyncio.to_thread(_approve_scope_sync, settings.db_path, version)
    if not ok:
        raise HTTPException(status_code=404, detail="Scope version not found")
    return {"status": "approved"}


@app.get("/scopes/{version}/proposal.md", response_class=PlainTextResponse)
async def download_proposal(version: int) -> str:
    settings = get_settings()
    row = await asyncio.to_thread(_get_scope_by_version_sync, settings.db_path, version)
    if row is None:
        raise HTTPException(status_code=404, detail="Scope version not found")
    status, _, proposal_md = row
    if status != "approved":
        raise HTTPException(status_code=403, detail="Scope must be approved before downloading proposal")
    return proposal_md


@app.post("/scopes/{version}/diff", response_model=ChangeReport)
async def diff_scope_endpoint(version: int, payload: DiffRequest) -> ChangeReport:
    settings = get_settings()
    row = await asyncio.to_thread(_get_scope_by_version_sync, settings.db_path, version)
    if row is None:
        raise HTTPException(status_code=404, detail="Scope version not found")
    _, v1, _ = row
    _, report, _ = await diff_scope(v1, payload.transcript, settings=settings)
    return report


@app.get("/changes/latest")
async def get_latest_changes() -> dict[str, Any]:
    settings = get_settings()
    await init_db(settings.db_path)
    return await asyncio.to_thread(_get_latest_change_report_sync, settings.db_path)
