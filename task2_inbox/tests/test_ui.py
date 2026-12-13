# Why: verifies GET / returns 200 HTML and POST /emails/{id}/action stores a row in actions.

import sqlite3
from pathlib import Path

import httpx
import pytest

from app.db import init_db
from app.main import app


async def test_ui_root_and_post_action_stores_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file = tmp_path / "inbox.db"
    await init_db(db_file)
    monkeypatch.setenv("INBOX_DB_PATH", str(db_file))

    with sqlite3.connect(db_file) as conn:
        conn.execute(
            """
            INSERT INTO emails (
                id, sender, subject, body, true_category, category, intent,
                urgency, sentiment, needs_kb, risk, injection_suspected, processed_at
            )
            VALUES ('e-ui', 'a@b.com', 'Help', 'How?', 'how_to', 'how_to', 'add_member', 2, 'neutral', 1, 'low', 0, '2026-01-01')
            """
        )
        conn.execute(
            """
            INSERT INTO drafts (
                email_id, subject, body, kb_sources, confidence, escalate,
                prompt_version, rules_version, status, latency_ms, cost_usd, created_at
            )
            VALUES ('e-ui', 'Re: Help', 'Click Add Member.', '[]', 0.9, 0, 'v1', 0, 'pending', 5.0, 0.0, '2026-01-01')
            """
        )
        conn.commit()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        r_home = await client.get("/")
        r_rules = await client.get("/rules")
        r_act = await client.post(
            "/emails/e-ui/action",
            json={"kind": "send_as_is", "final_text": "Click Add Member."},
        )

    assert r_home.status_code == 200
    assert "Customer Inbox" in r_home.text
    assert r_rules.status_code == 200
    assert r_act.status_code == 200

    with sqlite3.connect(db_file) as conn:
        rows = conn.execute("SELECT kind, final_text FROM actions").fetchall()
    assert rows == [("send_as_is", "Click Add Member.")]
