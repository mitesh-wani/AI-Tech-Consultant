# Why: tests v1->v2 scope diffing (unchanged reuse, changed delta, new, removed, out-of-scope,
# >20% scope-creep alert) and UI/approval download gating with fake LLM and MockTransport KB.

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.db import init_db
from app.diff import diff_scope
from app.main import app
from app.run import _save_scope_sync
from app.schemas import ConfigCheck, Question, Requirement, Scope, Task


class FakeDiffLLM:
    def __init__(self) -> None:
        self.messages = self

    async def create(self, **kwargs: Any) -> Any:
        desc = kwargs["tools"][0]["description"]
        if "diff_scope" in desc:
            payload = {
                "unchanged_ids": ["R1"],
                "changed": [
                    {
                        "requirement_id": "R2",
                        "old_text": "Two membership tiers",
                        "new_text": "Three membership tiers with coupons",
                        "quote": "we want three tiers plus coupons",
                        "vague": False,
                    }
                ],
                "removed_ids": ["R3"],
                "new_requirements": [
                    {
                        "id": "R4",
                        "text": "Force www domain redirect",
                        "quote": "force the www version",
                        "vague": False,
                    }
                ],
                "out_of_scope_asks": [
                    {
                        "text": "Twilio SMS urgent leak dispatch",
                        "quote": "blast an SMS via Twilio",
                        "reason": "Custom real-time SMS webhook outside v1 directory scope.",
                    }
                ],
            }
        elif "check_config" in desc:
            payload = {
                "requirement_id": "R2",
                "can_use_existing_setting": False,
                "setting_name": "none",
                "kb_source_url": "",
                "note": "Custom configuration/dev needed.",
            }
        elif "estimate_and_review" in desc:
            payload = {
                "tasks": [
                    {
                        "id": "T2_NEW",
                        "requirement_id": "R2",
                        "title": "Configure 3 tiers and coupons",
                        "hours_low": 3.0,
                        "hours_high": 5.0,
                        "assumptions": "Stripe active.",
                    },
                    {
                        "id": "T4",
                        "requirement_id": "R4",
                        "title": "Force www redirect",
                        "hours_low": 0.5,
                        "hours_high": 1.0,
                        "assumptions": "DNS ready.",
                    },
                    {
                        "id": "T_OOS1",
                        "requirement_id": "OOS1",
                        "title": "Twilio SMS dispatch",
                        "hours_low": 12.0,
                        "hours_high": 20.0,
                        "assumptions": "Twilio account provided.",
                    },
                ],
                "review_flags": ["Twilio SMS exceeds v1 budget."],
            }
        else:
            payload = {"proposal_md": "# Scope v2 Proposal (Draft)"}

        block = SimpleNamespace(type="tool_use", name="structured_output", input=payload)
        usage = SimpleNamespace(input_tokens=80, output_tokens=30)
        return SimpleNamespace(content=[block], usage=usage)


async def test_diff_scope_changed_new_removed_and_out_of_scope(tmp_path: Path) -> None:
    db_file = tmp_path / "scope.db"
    await init_db(db_file)

    v1 = Scope(
        version=1,
        requirements=[
            Requirement(id="R1", text="CSV member import", quote="import CSV", vague=False),
            Requirement(id="R2", text="Two membership tiers", quote="two tiers", vague=False),
            Requirement(id="R3", text="QuickBooks Desktop sync", quote="QuickBooks", vague=False),
        ],
        tasks=[
            Task(id="T1", requirement_id="R1", title="CSV Import", hours_low=1.0, hours_high=2.0, assumptions="UTF-8"),
            Task(id="T2", requirement_id="R2", title="2 Tiers", hours_low=1.0, hours_high=2.0, assumptions="Stripe"),
            Task(id="T3", requirement_id="R3", title="QuickBooks Sync", hours_low=6.0, hours_high=10.0, assumptions="API"),
        ],
        total_hours_low=8.0,
        total_hours_high=14.0,
        status="approved",
    )

    settings = Settings(llm_provider="anthropic", gemini_rpm=0, db_path=str(db_file), kb_url="http://kb.test")
    kb_transport = httpx.MockTransport(
        lambda _: httpx.Response(200, json={"can_answer": False, "answer": "No", "citations": []})
    )

    async with httpx.AsyncClient(transport=kb_transport) as kb_client:
        v2, report, _ = await diff_scope(
            v1,
            "Drop QuickBooks, change to 3 tiers, force www, and add Twilio SMS dispatch.",
            settings=settings,
            kb_client=kb_client,
            llm_client=FakeDiffLLM(),
        )

    assert v2.version == 2
    assert v2.status == "draft"
    # R1 task reused unchanged
    assert any(t.id == "T1" and t.hours_high == 2.0 for t in v2.tasks)
    assert len(report.unchanged) == 1
    assert len(report.changed) == 1
    assert report.changed[0].hours_delta_high == 3.0  # 5.0 - 2.0
    assert [r.id for r in report.new] == ["R4"]
    assert [r.id for r in report.removed] == ["R3"]
    assert len(report.out_of_scope_extra_quote) == 1
    assert report.quote_separately_alert is True


async def test_ui_and_proposal_download_gating(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file = tmp_path / "ui_scope.db"
    await init_db(db_file)
    monkeypatch.setenv("SCOPE_DB_PATH", str(db_file))

    v1 = Scope(
        version=1,
        requirements=[Requirement(id="R1", text="CSV import", quote="CSV", vague=False)],
        tasks=[Task(id="T1", requirement_id="R1", title="CSV", hours_low=1.0, hours_high=2.0, assumptions="UTF-8")],
        total_hours_low=1.0,
        total_hours_high=2.0,
        status="draft",
    )
    _save_scope_sync(
        db_file,
        v1,
        "# Draft Proposal",
        [Question(text="Launch date?", why="Timeline")],
        [ConfigCheck(requirement_id="R1", can_use_existing_setting=True, setting_name="CSV", kb_source_url="https://kb/1", note="Built-in")],
        [],
    )

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        assert (await client.get("/")).status_code == 200
        assert (await client.get("/changes")).status_code == 200
        # Blocked before approval
        assert (await client.get("/scopes/1/proposal.md")).status_code == 403
        # Approve then download
        assert (await client.post("/scopes/1/approve")).status_code == 200
        dl = await client.get("/scopes/1/proposal.md")
        assert dl.status_code == 200
        assert "Draft Proposal" in dl.text
