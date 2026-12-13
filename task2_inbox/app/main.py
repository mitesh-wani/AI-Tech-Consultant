# Why: exposes the Task 2 Inbox HTTP API, plain HTML UI (/ and /rules), and learning/rollback endpoints.

import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from app.config import BASE_DIR, get_settings
from app.db import init_db
from app.learn import ActionResult, record_action, rollback_rules
from app.pipeline import process_email
from app.schemas import EmailInput, ProcessedEmail
from app.ui import INBOX_HTML, RULES_HTML

EMAILS_FILE = BASE_DIR / "data" / "emails.json"


class ActionRequest(BaseModel):
    kind: Literal["send_as_is", "edited", "wrote_own"]
    final_text: str


class RollbackRequest(BaseModel):
    version: int


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    await init_db(settings.db_path)
    yield


app = FastAPI(title="Task 2 - Inbox Triage", lifespan=lifespan)


def _list_emails_sync(db_path: str | Path) -> list[dict[str, Any]]:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT e.id, e.sender, e.subject, e.category, e.urgency,
                   COALESCE(d.status, 'pending') AS draft_status,
                   EXISTS(
                       SELECT 1 FROM actions a
                       JOIN drafts d2 ON d2.id = a.draft_id
                       WHERE d2.email_id = e.id
                   ) AS has_action
            FROM emails e
            LEFT JOIN drafts d ON d.id = (SELECT MAX(id) FROM drafts WHERE email_id = e.id)
            ORDER BY e.processed_at DESC
            """
        ).fetchall()
    return [
        {
            "id": r[0],
            "from": r[1],
            "subject": r[2],
            "category": r[3],
            "urgency": r[4],
            "draft_status": r[5],
            "has_action": bool(r[6]),
        }
        for r in rows
    ]


def _get_email_detail_sync(db_path: str | Path, email_id: str) -> dict[str, Any] | None:
    with sqlite3.connect(db_path) as conn:
        erow = conn.execute(
            "SELECT id, sender, subject, body, category, intent, urgency, risk FROM emails WHERE id = ?",
            (email_id,),
        ).fetchone()
        if erow is None:
            return None
        drow = conn.execute(
            """
            SELECT id, subject, body, kb_sources, confidence, escalate, status, rules_version
            FROM drafts WHERE email_id = ? ORDER BY id DESC LIMIT 1
            """,
            (email_id,),
        ).fetchone()
    draft = None
    if drow:
        draft = {
            "id": drow[0],
            "subject": drow[1],
            "body": drow[2],
            "kb_sources": json.loads(drow[3]),
            "confidence": drow[4],
            "escalate": bool(drow[5]),
            "status": drow[6],
            "rules_version": drow[7],
        }
    return {
        "id": erow[0],
        "from": erow[1],
        "subject": erow[2],
        "body": erow[3],
        "category": erow[4],
        "intent": erow[5],
        "urgency": erow[6],
        "risk": erow[7],
        "draft": draft,
    }


def _latest_draft_id_sync(db_path: str | Path, email_id: str) -> int | None:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT id FROM drafts WHERE email_id = ? ORDER BY id DESC LIMIT 1",
            (email_id,),
        ).fetchone()
    return int(row[0]) if row else None


def _get_rules_data_sync(db_path: str | Path) -> dict[str, Any]:
    with sqlite3.connect(db_path) as conn:
        ver_row = conn.execute("SELECT COALESCE(MAX(rules_version), 0) FROM rules WHERE active = 1").fetchone()
        rules = conn.execute(
            "SELECT id, kind_key, rule, confidence_count, rules_version FROM rules WHERE active = 1 ORDER BY confidence_count DESC, id DESC"
        ).fetchall()
        states = conn.execute(
            "SELECT kind_key, auto_send, consecutive_unchanged, updated_at FROM autosend_state ORDER BY kind_key"
        ).fetchall()
        logs = conn.execute(
            "SELECT id, kind_key, event, reason, ts FROM autosend_log ORDER BY id DESC LIMIT 50"
        ).fetchall()
    return {
        "rules_version": int(ver_row[0]),
        "rules": [
            {"id": r[0], "kind_key": r[1], "rule": r[2], "confidence_count": r[3], "rules_version": r[4]}
            for r in rules
        ],
        "autosend_state": [
            {"kind_key": s[0], "auto_send": bool(s[1]), "consecutive_unchanged": s[2], "updated_at": s[3]}
            for s in states
        ],
        "autosend_log": [
            {"id": l[0], "kind_key": l[1], "event": l[2], "reason": l[3], "ts": l[4]}
            for l in logs
        ],
    }


@app.get("/", response_class=HTMLResponse)
async def inbox_page() -> str:
    return INBOX_HTML


@app.get("/rules", response_class=HTMLResponse)
async def rules_page() -> str:
    return RULES_HTML


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/process-email", response_model=ProcessedEmail)
async def process_email_endpoint(email: EmailInput) -> ProcessedEmail:
    settings = get_settings()
    return await process_email(email, settings=settings)


@app.get("/emails")
async def list_emails() -> list[dict[str, Any]]:
    settings = get_settings()
    await init_db(settings.db_path)
    return await asyncio.to_thread(_list_emails_sync, settings.db_path)


@app.post("/emails/load-sample")
async def load_sample_emails() -> dict[str, int]:
    settings = get_settings()
    await init_db(settings.db_path)
    raw = json.loads(EMAILS_FILE.read_text(encoding="utf-8"))
    existing = {e["id"] for e in await asyncio.to_thread(_list_emails_sync, settings.db_path)}
    to_run = [EmailInput.model_validate(item) for item in raw if item["id"] not in existing][:5]
    for email in to_run:
        await process_email(email, settings=settings)
    return {"loaded": len(to_run)}


@app.get("/emails/{email_id}")
async def get_email(email_id: str) -> dict[str, Any]:
    settings = get_settings()
    detail = await asyncio.to_thread(_get_email_detail_sync, settings.db_path, email_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Email not found")
    return detail


@app.post("/emails/{email_id}/action", response_model=ActionResult)
async def post_email_action(email_id: str, payload: ActionRequest) -> ActionResult:
    settings = get_settings()
    draft_id = await asyncio.to_thread(_latest_draft_id_sync, settings.db_path, email_id)
    if draft_id is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    return await record_action(
        draft_id=draft_id,
        kind=payload.kind,
        final_text=payload.final_text,
        settings=settings,
    )


@app.get("/rules-data")
async def get_rules_data() -> dict[str, Any]:
    settings = get_settings()
    await init_db(settings.db_path)
    return await asyncio.to_thread(_get_rules_data_sync, settings.db_path)


@app.post("/rules/rollback")
async def post_rules_rollback(payload: RollbackRequest) -> dict[str, int]:
    settings = get_settings()
    active_count = await rollback_rules(payload.version, db_path=settings.db_path)
    return {"version": payload.version, "active_rules": active_count}
