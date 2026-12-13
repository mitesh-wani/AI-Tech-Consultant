# Why: earns and revokes per-kind_key auto-send based on consecutive unchanged human sends
# while strictly blocking high-risk, refund, complaint, escalated, or injection emails.

import asyncio
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

UNCHANGED_SIMILARITY = 0.97
REVOKE_SIMILARITY = 0.85
CONSECUTIVE_REQUIRED = 20
FORBIDDEN_CATEGORIES = {"refund", "complaint"}


def is_autosend_eligible(
    category: str,
    risk: str,
    escalate: bool,
    injection_suspected: bool,
) -> bool:
    if risk == "high" or category in FORBIDDEN_CATEGORIES or escalate or injection_suspected:
        return False
    return True


def is_autosend_enabled_sync(db_path: str | Path, kind_key: str) -> bool:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT auto_send FROM autosend_state WHERE kind_key = ?",
            (kind_key,),
        ).fetchone()
    return bool(row and row[0] == 1)


async def is_autosend_enabled(db_path: str | Path, kind_key: str) -> bool:
    return await asyncio.to_thread(is_autosend_enabled_sync, db_path, kind_key)


def update_autosend_on_action_sync(
    db_path: str | Path,
    kind_key: str,
    similarity: float,
    category: str,
    risk: str,
    escalate: bool,
    injection_suspected: bool,
) -> bool:
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT auto_send, consecutive_unchanged FROM autosend_state WHERE kind_key = ?",
            (kind_key,),
        ).fetchone()
        was_enabled = bool(row and row[0] == 1)
        consecutive = int(row[1]) if row else 0

        if similarity < REVOKE_SIMILARITY:
            new_enabled = 0
            new_consecutive = 0
            if was_enabled:
                conn.execute(
                    "INSERT INTO autosend_log (kind_key, event, reason, ts) VALUES (?, 'revoked', ?, ?)",
                    (kind_key, f"similarity {similarity:.2f} < {REVOKE_SIMILARITY}", now),
                )
        elif not is_autosend_eligible(category, risk, escalate, injection_suspected):
            new_enabled = 0
            new_consecutive = 0
        elif similarity >= UNCHANGED_SIMILARITY:
            new_consecutive = consecutive + 1
            new_enabled = 1 if (was_enabled or new_consecutive >= CONSECUTIVE_REQUIRED) else 0
            if not was_enabled and new_enabled == 1:
                conn.execute(
                    "INSERT INTO autosend_log (kind_key, event, reason, ts) VALUES (?, 'enabled', ?, ?)",
                    (kind_key, f"{CONSECUTIVE_REQUIRED} consecutive unchanged sends", now),
                )
        else:
            new_enabled = 1 if was_enabled else 0
            new_consecutive = 0

        conn.execute(
            """
            INSERT INTO autosend_state (kind_key, auto_send, consecutive_unchanged, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(kind_key) DO UPDATE SET
                auto_send = excluded.auto_send,
                consecutive_unchanged = excluded.consecutive_unchanged,
                updated_at = excluded.updated_at
            """,
            (kind_key, new_enabled, new_consecutive, now),
        )
        conn.commit()
    return new_enabled == 1
