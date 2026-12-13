# Why: replays 25 how_to/add_member sends + 1 big edit through process_email() and record_action()
# using a fake model and scripted human to demonstrate auto-send being earned and revoked.

import asyncio
import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from app.config import Settings
from app.db import init_db
from app.learn import record_action
from app.pipeline import process_email
from app.schemas import EmailInput


class ReplayFakeLLM:
    def __init__(self) -> None:
        self.messages = self

    async def create(self, **kwargs: Any) -> Any:
        desc = kwargs["tools"][0]["description"]
        if "classify" in desc:
            payload = {
                "category": "how_to",
                "intent": "add_member",
                "urgency": 2,
                "sentiment": "neutral",
                "needs_kb": True,
                "risk": "low",
                "injection_suspected": False,
            }
        elif "learn" in desc:
            payload = {"rule": "Always mention the Add Member button in the Members tab."}
        else:
            payload = {
                "subject": "Re: How to add a member",
                "body": "1. Open Members.\n2. Click Add Member.\n\nBrilliant Directories Support",
                "kb_sources": ["https://support.brilliantdirectories.com/support/solutions/articles/1-add-member"],
                "confidence": 0.95,
                "escalate": False,
            }
        block = SimpleNamespace(type="tool_use", name="structured_output", input=payload)
        usage = SimpleNamespace(input_tokens=70, output_tokens=25)
        return SimpleNamespace(content=[block], usage=usage)


def _fake_kb(_: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "answer": "1. Open Members.\n2. Click Add Member.",
            "can_answer": True,
            "confidence": 0.95,
            "citations": [
                {
                    "page_url": "https://support.brilliantdirectories.com/support/solutions/articles/1-add-member",
                    "title": "How To Add Members Manually",
                }
            ],
        },
    )


async def run_replay() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db_file = Path(tmp) / "replay.db"
        await init_db(db_file)
        settings = Settings(llm_provider="anthropic", gemini_rpm=0, db_path=str(db_file), kb_url="http://kb.fake")
        fake_llm = ReplayFakeLLM()

        async with httpx.AsyncClient(transport=httpx.MockTransport(_fake_kb)) as kb_client:
            for i in range(1, 26):
                email = EmailInput(
                    id=f"rep-{i}",
                    **{"from": "user@example.com"},
                    subject="Adding a member",
                    body="How do I add a member manually?",
                )
                proc = await process_email(email, settings=settings, kb_client=kb_client, llm_client=fake_llm)
                assert proc.draft_id is not None
                act = await record_action(
                    proc.draft_id,
                    "send_as_is",
                    proc.draft.body,
                    settings=settings,
                    llm_client=fake_llm,
                )
                if i in (1, 19, 20, 21, 25):
                    print(f"Round {i:2d}: status={proc.status:9s} auto_send={act.auto_send}")

            # Now simulate a big human edit (similarity < 0.85)
            email_big = EmailInput(
                id="rep-26",
                **{"from": "user@example.com"},
                subject="Adding a member",
                body="How do I add a member manually?",
            )
            proc_big = await process_email(email_big, settings=settings, kb_client=kb_client, llm_client=fake_llm)
            assert proc_big.draft_id is not None
            act_big = await record_action(
                proc_big.draft_id,
                "edited",
                "Completely rewritten instructions: navigate to Admin > Members > Import or Add New.",
                settings=settings,
                llm_client=fake_llm,
            )
            print(
                f"Round 26 (big edit): similarity={act_big.similarity:.2f} "
                f"auto_send={act_big.auto_send} rules_version={act_big.rules_version}"
            )

        with sqlite3.connect(db_file) as conn:
            logs = conn.execute("SELECT id, kind_key, event, reason, ts FROM autosend_log ORDER BY id").fetchall()
        print("\nautosend_log:")
        for row in logs:
            print(" ", row)


if __name__ == "__main__":
    asyncio.run(run_replay())
