# Why: verifies transcript chunking, requirement deduplication, HTTP-only Task 1 KB config checks,
# combined estimate+review, and draft-only SQLite persistence using fake LLM and MockTransport KB.

import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from app.agents import chunk_transcript, extract_requirements
from app.config import Settings
from app.db import init_db
from app.run import run_scope


class FakeScopeLLM:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.messages = self

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        desc = kwargs["tools"][0]["description"]
        user_msg = kwargs["messages"][0]["content"]

        if "extract_requirements" in desc:
            payload = {
                "requirements": [
                    {
                        "id": "R1",
                        "text": "Import 420 existing members from CSV with special characters.",
                        "quote": "clean way to import our existing members from CSV",
                        "vague": False,
                    },
                    {
                        "id": "R2",
                        "text": "Make search better for homeowners.",
                        "quote": "make search better",
                        "vague": True,
                    },
                ]
            }
        elif "clarifying_questions" in desc:
            payload = {
                "questions": [
                    {
                        "text": "What does 'make search better' mean—keyword autosuggest, zip radius, or both?",
                        "why": "Clarifies acceptance criteria for R2.",
                    }
                ]
            }
        elif "check_config" in desc:
            is_csv = "R1" in user_msg
            payload = {
                "requirement_id": "R1" if is_csv else "R2",
                "can_use_existing_setting": is_csv,
                "setting_name": "Member CSV Import (UTF-8)" if is_csv else "none",
                "kb_source_url": (
                    "https://support.brilliantdirectories.com/support/solutions/articles/12000001776-importing-tricks"
                    if is_csv
                    else ""
                ),
                "note": "Built-in UTF-8 CSV import handles special characters." if is_csv else "Needs custom search tuning.",
            }
        elif "estimate_and_review" in desc:
            payload = {
                "tasks": [
                    {
                        "id": "T1",
                        "requirement_id": "R1",
                        "title": "Configure UTF-8 member CSV import",
                        "hours_low": 0.5,
                        "hours_high": 2.0,
                        "assumptions": "Client provides clean UTF-8 CSV.",
                    },
                    {
                        "id": "T2",
                        "requirement_id": "R2",
                        "title": "Custom search tuning",
                        "hours_low": 4.0,
                        "hours_high": 8.0,
                        "assumptions": "Depends on clarifying question answer.",
                    },
                ],
                "review_flags": ["R2 is vague until search criteria are confirmed."],
            }
        else:
            payload = {
                "proposal_md": "# Project Proposal (Draft)\n\n## Scope\n- R1: CSV Import\n- R2: Search\n"
            }

        block = SimpleNamespace(type="tool_use", name="structured_output", input=payload)
        usage = SimpleNamespace(input_tokens=100, output_tokens=40)
        return SimpleNamespace(content=[block], usage=usage)


async def test_run_scope_end_to_end_draft_only(tmp_path: Path) -> None:
    db_file = tmp_path / "scope.db"
    await init_db(db_file)
    kb_calls: list[str] = []

    def kb_handler(request: httpx.Request) -> httpx.Response:
        kb_calls.append(str(request.url))
        body = request.content.decode("utf-8")
        if "CSV" in body:
            return httpx.Response(
                200,
                json={
                    "can_answer": True,
                    "answer": "Brilliant Directories supports UTF-8 CSV member imports.",
                    "citations": [
                        {
                            "page_url": "https://support.brilliantdirectories.com/support/solutions/articles/12000001776-importing-tricks",
                            "title": "Importing CSV Files With Special Characters",
                        }
                    ],
                },
            )
        return httpx.Response(200, json={"can_answer": False, "answer": "No direct setting.", "citations": []})

    settings = Settings(
        llm_provider="anthropic",
        gemini_rpm=0,
        db_path=str(db_file),
        kb_url="http://kb.test",
        hourly_rate=125.0,
    )
    fake_llm = FakeScopeLLM()

    async with httpx.AsyncClient(transport=httpx.MockTransport(kb_handler)) as kb_client:
        res = await run_scope(
            ["transcripts/meeting1.txt"],
            settings=settings,
            kb_client=kb_client,
            llm_client=fake_llm,
        )

    assert res.scope.status == "draft"
    assert res.scope.version == 1
    assert len(res.scope.requirements) == 2
    assert len(kb_calls) == 2
    assert res.config_checks[0].can_use_existing_setting is True
    assert res.scope.total_hours_low == 4.5
    assert res.scope.total_hours_high == 10.0
    assert "Project Proposal" in res.proposal_md

    with sqlite3.connect(db_file) as conn:
        rows = conn.execute("SELECT version, status FROM scopes").fetchall()
        llm_count = conn.execute("SELECT COUNT(*) FROM llm_calls").fetchone()[0]
    assert rows == [(1, "draft")]
    assert llm_count == 6


async def test_long_transcript_chunks_and_deduplicates(tmp_path: Path) -> None:
    db_file = tmp_path / "scope_long.db"
    await init_db(db_file)
    long_text = " ".join(["word"] * 3500)
    chunks = chunk_transcript(long_text, max_words=3000, overlap_words=200)
    assert len(chunks) == 2

    settings = Settings(llm_provider="anthropic", gemini_rpm=0, db_path=str(db_file))
    fake_llm = FakeScopeLLM()
    reqs = await extract_requirements(long_text, settings=settings, llm_client=fake_llm)
    # Both chunks return the same 2 requirements; deduplication collapses them to 2 unique items.
    assert len(reqs) == 2
    assert [r.id for r in reqs] == ["R1", "R2"]
