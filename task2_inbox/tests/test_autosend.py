# Why: verifies auto-send earning (20th unchanged), revocation (<0.85), safety blocks (refund),
# rule deduplication/confidence_count increment, rule rollback, and auto_sent status in process_email.

import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from app.config import Settings
from app.db import init_db
from app.learn import get_top_rules_sync, record_action, rollback_rules
from app.pipeline import process_email
from app.schemas import EmailInput


class FakeLearnAndPipelineLLM:
    def __init__(self, category: str = "how_to", intent: str = "add_member", rule: str = "Always link the Members menu.") -> None:
        self.category = category
        self.intent = intent
        self.rule = rule
        self.calls: list[dict[str, Any]] = []
        self.messages = self

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        desc = kwargs["tools"][0]["description"]
        if "classify" in desc:
            payload = {
                "category": self.category,
                "intent": self.intent,
                "urgency": 2,
                "sentiment": "neutral",
                "needs_kb": False,
                "risk": "low",
                "injection_suspected": False,
            }
        elif "learn" in desc:
            payload = {"rule": self.rule}
        else:
            payload = {
                "subject": "Re: Help",
                "body": "Go to Members and click Add Member.\n\nBrilliant Directories Support",
                "kb_sources": [],
                "confidence": 0.95,
                "escalate": False,
            }
        block = SimpleNamespace(type="tool_use", name="structured_output", input=payload)
        usage = SimpleNamespace(input_tokens=50, output_tokens=20)
        return SimpleNamespace(content=[block], usage=usage)


def _seed_draft(db_path: Path, email_id: str, category: str, intent: str, body: str, escalate: int = 0) -> int:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO emails (
                id, sender, subject, body, true_category, category, intent,
                urgency, sentiment, needs_kb, risk, injection_suspected, processed_at
            )
            VALUES (?, 'u@example.com', 'Subj', 'Body', ?, ?, ?, 2, 'neutral', 0, 'low', 0, '2026-01-01')
            """,
            (email_id, category, category, intent),
        )
        cur = conn.execute(
            """
            INSERT INTO drafts (
                email_id, subject, body, kb_sources, confidence, escalate,
                prompt_version, rules_version, status, latency_ms, cost_usd, created_at
            )
            VALUES (?, 'Re: Subj', ?, '[]', 0.9, ?, 'v1', 0, 'pending', 10.0, 0.0, '2026-01-01')
            """,
            (email_id, body, escalate),
        )
        conn.commit()
        return int(cur.lastrowid)  # type: ignore[arg-type]


async def test_autosend_earned_at_20_and_revoked_on_big_edit(tmp_path: Path) -> None:
    db_file = tmp_path / "inbox.db"
    await init_db(db_file)
    settings = Settings(llm_provider="anthropic", gemini_rpm=0, db_path=str(db_file))
    body = "Go to Members and click Add Member.\n\nBrilliant Directories Support"
    fake_llm = FakeLearnAndPipelineLLM()

    for i in range(1, 20):
        did = _seed_draft(db_file, f"e-{i}", "how_to", "add_member", body)
        res = await record_action(did, "send_as_is", body, settings=settings, llm_client=fake_llm)
        assert res.auto_send is False

    did_20 = _seed_draft(db_file, "e-20", "how_to", "add_member", body)
    res_20 = await record_action(did_20, "send_as_is", body, settings=settings, llm_client=fake_llm)
    assert res_20.auto_send is True

    # New email of same kind gets status='auto_sent'
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200))) as kb:
        proc = await process_email(
            EmailInput(id="e-auto", **{"from": "a@b.com"}, subject="Add", body="How to add?"),
            settings=settings,
            kb_client=kb,
            llm_client=fake_llm,
        )
    assert proc.status == "auto_sent"

    # Big edit (similarity < 0.85) revokes auto_send
    did_edit = _seed_draft(db_file, "e-21", "how_to", "add_member", body)
    res_edit = await record_action(
        did_edit,
        "edited",
        "Completely different manual response written from scratch for this customer.",
        settings=settings,
        llm_client=fake_llm,
    )
    assert res_edit.similarity < 0.85
    assert res_edit.auto_send is False

    with sqlite3.connect(db_file) as conn:
        events = conn.execute("SELECT event FROM autosend_log ORDER BY id").fetchall()
    assert events == [("enabled",), ("revoked",)]


async def test_refund_never_enables_autosend_even_after_30(tmp_path: Path) -> None:
    db_file = tmp_path / "inbox.db"
    await init_db(db_file)
    settings = Settings(llm_provider="anthropic", gemini_rpm=0, db_path=str(db_file))
    body = "A specialist is reviewing your refund request.\n\nBrilliant Directories Support"

    for i in range(1, 31):
        did = _seed_draft(db_file, f"r-{i}", "refund", "cancel_plan", body, escalate=1)
        res = await record_action(did, "send_as_is", body, settings=settings)
        assert res.auto_send is False


async def test_duplicate_rule_increments_confidence_and_rollback_restores(tmp_path: Path) -> None:
    db_file = tmp_path / "inbox.db"
    await init_db(db_file)
    settings = Settings(llm_provider="anthropic", gemini_rpm=0, db_path=str(db_file))
    orig = "Click Members."

    llm1 = FakeLearnAndPipelineLLM(rule="Always include a link to the Members menu.")
    d1 = _seed_draft(db_file, "d1", "how_to", "add_member", orig)
    r1 = await record_action(d1, "edited", "Click Members at /admin/members.", settings=settings, llm_client=llm1)
    assert r1.rules_version == 1

    d2 = _seed_draft(db_file, "d2", "how_to", "add_member", orig)
    r2 = await record_action(d2, "edited", "Click Members at /admin/members now.", settings=settings, llm_client=llm1)
    assert r2.rules_version == 2

    with sqlite3.connect(db_file) as conn:
        rows = conn.execute("SELECT rule, confidence_count FROM rules WHERE active = 1").fetchall()
    assert len(rows) == 1
    assert rows[0][1] == 2

    # Add a second distinct rule at version 3, then rollback to version 2
    llm2 = FakeLearnAndPipelineLLM(rule="Mention CSV import as an alternative for bulk adds.")
    d3 = _seed_draft(db_file, "d3", "how_to", "add_member", orig)
    r3 = await record_action(d3, "edited", "You can also import via CSV.", settings=settings, llm_client=llm2)
    assert r3.rules_version == 3

    active_after_rollback = await rollback_rules(2, db_path=db_file)
    assert active_after_rollback == 1
    top_rules, ver = get_top_rules_sync(db_file, "how_to/add_member", limit=5)
    assert len(top_rules) == 1
    assert "Members menu" in top_rules[0]
    assert ver == 2
