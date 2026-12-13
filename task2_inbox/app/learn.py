# Why: records human review actions, distills edits into deduplicated versioned rules,
# supports rule rollback, and updates auto-send eligibility.

import asyncio
import difflib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from app.autosend import update_autosend_on_action_sync
from app.config import BASE_DIR, Settings, get_settings
from app.llm import call_claude

PROMPT_VERSION = "v1"
LEARN_PROMPT = BASE_DIR / "prompts" / PROMPT_VERSION / "learn.md"


class LearnedRule(BaseModel):
    rule: str


class ActionResult(BaseModel):
    action_id: int
    draft_id: int
    kind_key: str
    similarity: float
    rules_version: int
    auto_send: bool
    learned_rule: str | None = None


def _load_draft_context_sync(
    db_path: str | Path,
    draft_id: int,
) -> tuple[str, str, str, str, bool, bool]:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT d.body, e.category, e.intent, e.risk, d.escalate, e.injection_suspected
            FROM drafts d
            JOIN emails e ON e.id = d.email_id
            WHERE d.id = ?
            """,
            (draft_id,),
        ).fetchone()
    if row is None:
        raise KeyError(f"Draft {draft_id} not found")
    return str(row[0]), str(row[1]), str(row[2]), str(row[3]), bool(row[4]), bool(row[5])


def _insert_action_sync(
    db_path: str | Path,
    draft_id: int,
    kind: str,
    final_text: str,
    similarity: float,
) -> int:
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO actions (draft_id, kind, final_text, similarity, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (draft_id, kind, final_text, similarity, now),
        )
        conn.commit()
        return int(cur.lastrowid)  # type: ignore[arg-type]


def _upsert_rule_sync(db_path: str | Path, kind_key: str, rule_text: str) -> int:
    clean_rule = " ".join(rule_text.strip().split())
    with sqlite3.connect(db_path) as conn:
        max_ver_row = conn.execute("SELECT COALESCE(MAX(rules_version), 0) FROM rules").fetchone()
        new_version = int(max_ver_row[0]) + 1

        existing = conn.execute(
            "SELECT id, rule FROM rules WHERE kind_key = ? AND active = 1",
            (kind_key,),
        ).fetchall()

        matched_id: int | None = None
        for rid, existing_rule in existing:
            ratio = difflib.SequenceMatcher(None, clean_rule.lower(), existing_rule.lower()).ratio()
            if ratio >= 0.85:
                matched_id = int(rid)
                break

        if matched_id is not None:
            conn.execute(
                "UPDATE rules SET confidence_count = confidence_count + 1, rules_version = ? WHERE id = ?",
                (new_version, matched_id),
            )
        else:
            conn.execute(
                """
                INSERT INTO rules (kind_key, rule, confidence_count, rules_version, active)
                VALUES (?, ?, 1, ?, 1)
                """,
                (kind_key, clean_rule, new_version),
            )
        conn.commit()
    return new_version


def get_top_rules_sync(db_path: str | Path, kind_key: str, limit: int = 5) -> tuple[list[str], int]:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT rule FROM rules
            WHERE kind_key = ? AND active = 1
            ORDER BY confidence_count DESC, id DESC
            LIMIT ?
            """,
            (kind_key, limit),
        ).fetchall()
        ver_row = conn.execute(
            "SELECT COALESCE(MAX(rules_version), 0) FROM rules WHERE active = 1"
        ).fetchone()
    return [str(r[0]) for r in rows], int(ver_row[0])


def get_recent_examples_sync(db_path: str | Path, kind_key: str, limit: int = 2) -> list[tuple[str, str]]:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT d.subject, a.final_text
            FROM actions a
            JOIN drafts d ON d.id = a.draft_id
            JOIN emails e ON e.id = d.email_id
            WHERE a.kind = 'send_as_is'
              AND (e.category || '/' || e.intent) = ?
            ORDER BY a.id DESC
            LIMIT ?
            """,
            (kind_key, limit),
        ).fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]


def rollback_rules_sync(version: int, db_path: str | Path) -> int:
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE rules SET active = 1 WHERE rules_version <= ?", (version,))
        conn.execute("UPDATE rules SET active = 0 WHERE rules_version > ?", (version,))
        active_count = conn.execute("SELECT COUNT(*) FROM rules WHERE active = 1").fetchone()[0]
        conn.commit()
    return int(active_count)


async def rollback_rules(version: int, db_path: str | Path | None = None) -> int:
    target_db = db_path or get_settings().db_path
    return await asyncio.to_thread(rollback_rules_sync, version, target_db)


async def record_action(
    draft_id: int,
    kind: Literal["send_as_is", "edited", "wrote_own"],
    final_text: str,
    db_path: str | Path | None = None,
    settings: Settings | None = None,
    llm_client: Any | None = None,
) -> ActionResult:
    cfg = settings or get_settings()
    target_db = db_path or cfg.db_path
    original_body, category, intent, risk, escalate, injection_suspected = await asyncio.to_thread(
        _load_draft_context_sync, target_db, draft_id
    )
    kind_key = f"{category}/{intent}"
    similarity = round(
        difflib.SequenceMatcher(None, original_body.strip(), final_text.strip()).ratio(),
        4,
    )
    action_id = await asyncio.to_thread(_insert_action_sync, target_db, draft_id, kind, final_text, similarity)

    _, rules_version = await asyncio.to_thread(get_top_rules_sync, target_db, kind_key, 5)
    learned_rule: str | None = None
    if kind in ("edited", "wrote_own"):
        learn_sys = LEARN_PROMPT.read_text(encoding="utf-8")
        user_msg = (
            f"<kind_key>{kind_key}</kind_key>\n"
            f"<original_draft>\n{original_body}\n</original_draft>\n"
            f"<final_text>\n{final_text}\n</final_text>"
        )
        learned, _ = await call_claude(
            task="learn",
            model=cfg.classify_model,
            system=learn_sys,
            messages=[{"role": "user", "content": user_msg}],
            output_model=LearnedRule,
            prompt_version=PROMPT_VERSION,
            db_path=target_db,
            client=llm_client,
            settings=cfg,
        )
        learned_rule = learned.rule.strip()
        rules_version = await asyncio.to_thread(_upsert_rule_sync, target_db, kind_key, learned_rule)

    auto_send = await asyncio.to_thread(
        update_autosend_on_action_sync,
        target_db,
        kind_key,
        similarity,
        category,
        risk,
        escalate,
        injection_suspected,
    )
    return ActionResult(
        action_id=action_id,
        draft_id=draft_id,
        kind_key=kind_key,
        similarity=similarity,
        rules_version=rules_version,
        auto_send=auto_send,
        learned_rule=learned_rule,
    )
