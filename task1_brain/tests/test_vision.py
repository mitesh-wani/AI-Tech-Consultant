# Why: tests image downloading, <5KB filtering, sha256 deduplication, image chunk indexing,
# and /ask image attachment using a fake vision model and tiny PNG bytes.

import base64
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from app.ask import answer_question
from app.config import Settings
from app.db import init_db
from app.vision import process_images

# Valid 1x1 transparent PNG
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


class FakeEmbedder:
    name = "fake-embedder-v1"

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[float(t.lower().count("billing")), float(t.lower().count("button")), 1.0] for t in texts]


class FakeVisionAndAnswerClient:
    def __init__(self) -> None:
        self.vision_calls = 0
        self.messages = self

    async def create(self, **kwargs: Any) -> Any:
        tools = kwargs.get("tools", [])
        desc = tools[0]["description"] if tools else ""
        if "vision" in desc:
            self.vision_calls += 1
            payload = {
                "caption": "Shows the Billing tab with the Save Plan button highlighted. This is step 2.",
                "ui_text": "Billing, Save Plan",
            }
        else:
            payload = {
                "answer": "1. Open the Billing tab.\n2. Click Save Plan.",
                "can_answer": True,
                "confidence": 0.92,
                "citations": [
                    {
                        "page_url": "https://support.brilliantdirectories.com/support/solutions/articles/1-billing",
                        "title": "Billing Guide",
                    }
                ],
            }
        block = SimpleNamespace(type="tool_use", name="structured_output", input=payload)
        usage = SimpleNamespace(input_tokens=150, output_tokens=40)
        return SimpleNamespace(content=[block], usage=usage)


def _seed_page_and_images(db_path: Path, urls: list[tuple[str, str]]) -> None:
    page_url = "https://support.brilliantdirectories.com/support/solutions/articles/1-billing"
    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT INTO pages (url, content_hash, status) VALUES (?, 'h1', 'done')", (page_url,))
        conn.execute(
            "INSERT INTO articles (url, kind, title, breadcrumb, body_markdown, content_hash, parsed_at) "
            "VALUES (?, 'article', 'Billing Guide', ?, 'See screenshot.', 'h1', '2026-01-01')",
            (page_url, json.dumps(["Finance", "Billing Guide"])),
        )
        for pos, (img_url, alt) in enumerate(urls):
            conn.execute(
                "INSERT INTO images (page_url, image_url, alt, position) VALUES (?, ?, ?, ?)",
                (page_url, img_url, alt, pos),
            )
        conn.commit()


async def test_vision_skips_small_dedups_identical_and_attaches_in_ask(tmp_path: Path) -> None:
    db_file = tmp_path / "brain.db"
    data_dir = tmp_path / "data"
    chroma_dir = data_dir / "chroma"
    await init_db(db_file)

    img_small = "https://cdn.example.com/tiny.png"
    img_one = "https://cdn.example.com/screen1.png"
    img_dup = "https://cdn.example.com/screen1-copy.png"
    _seed_page_and_images(
        db_file,
        [(img_small, "tiny"), (img_one, "billing screen"), (img_dup, "billing screen copy")],
    )

    large_png = TINY_PNG + b"\x00" * 6000  # > 5 KB

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == img_small:
            return httpx.Response(200, content=TINY_PNG, headers={"content-type": "image/png"})
        return httpx.Response(200, content=large_png, headers={"content-type": "image/png"})

    settings = Settings(
        llm_provider="anthropic",
        db_path=str(db_file),
        data_dir=str(data_dir),
        chroma_dir=str(chroma_dir),
        crawl_delay=0.0,
        concurrency=1,
        min_retrieval_score=0.01,
    )
    embedder = FakeEmbedder()
    fake_llm = FakeVisionAndAnswerClient()

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        summary = await process_images(
            http_client=http_client,
            settings=settings,
            embedder=embedder,
            llm_client=fake_llm,
        )

    assert summary.count == 2
    assert summary.duplicates == 1
    assert fake_llm.vision_calls == 1

    with sqlite3.connect(db_file) as conn:
        img_chunks = conn.execute("SELECT kind, image_url, text FROM chunks WHERE kind = 'image'").fetchall()
    assert len(img_chunks) == 2
    assert "Save Plan" in img_chunks[0][2]

    ask_res = await answer_question(
        "Where is the Save Plan button in Billing?",
        embedder=embedder,
        settings=settings,
        claude_client=fake_llm,
    )
    assert ask_res.can_answer is True
    assert len(ask_res.images) == 2
    assert "Billing tab" in ask_res.images[0].caption
