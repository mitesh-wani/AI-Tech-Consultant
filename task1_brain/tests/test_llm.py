# Why: verifies the LLM_PROVIDER switch (anthropic vs gemini), Pydantic validation retries,
# and zero-cost free-tier logging in llm_calls using fake clients only.

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel

from app.db import init_db
from app.llm import call_claude


class SampleOut(BaseModel):
    answer: str
    can_answer: bool


class _FakeGeminiModels:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def generate_content(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        text = self._responses.pop(0)
        usage = SimpleNamespace(prompt_token_count=80, candidates_token_count=20)
        return SimpleNamespace(text=text, usage_metadata=usage)


class FakeGeminiClient:
    def __init__(self, responses: list[str]) -> None:
        self.models = _FakeGeminiModels(responses)
        self.aio = SimpleNamespace(models=self.models)


async def test_gemini_provider_with_retry_and_zero_cost(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file = tmp_path / "brain.db"
    await init_db(db_file)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-flash")

    fake_gemini = FakeGeminiClient(
        [
            "not valid json",
            json.dumps({"answer": "Go to Members.", "can_answer": True}),
        ]
    )

    out, meta = await call_claude(
        task="answer",
        model="claude-sonnet-4-20250514",
        system="Be concise.",
        messages=[{"role": "user", "content": "How?"}],
        output_model=SampleOut,
        prompt_version="v1",
        db_path=db_file,
        client=fake_gemini,
    )

    assert out.answer == "Go to Members."
    assert out.can_answer is True
    assert len(fake_gemini.models.calls) == 2
    assert fake_gemini.models.calls[0]["model"] == "gemini-2.5-flash"
    assert meta.cost_usd == 0.0
    assert meta.input_tokens == 160
    assert meta.output_tokens == 40

    with sqlite3.connect(db_file) as conn:
        row = conn.execute(
            "SELECT task, model, cost_usd, prompt_version FROM llm_calls"
        ).fetchone()
    assert row == ("answer", "gemini-2.5-flash", 0.0, "v1")
