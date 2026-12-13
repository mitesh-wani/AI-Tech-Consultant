# Why: verifies incremental sitemap refresh (removed URLs purged, changed articles replaced)
# and the expert-answer loop with tie-breaking priority, using fake clients only.

import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from app.ask import answer_question
from app.config import Settings
from app.db import init_db
from app.expert import answer_expert_task, list_open_expert_tasks
from app.refresh import refresh_kb
from app.search import hybrid_search


class FakeEmbedder:
    name = "fake-embedder-v1"

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            lower = text.lower()
            vectors.append([
                float(lower.count("alpha") + lower.count("custom")),
                float(lower.count("beta") + lower.count("updated")),
                float(lower.count("sso") + lower.count("expert")),
                1.0,
            ])
        return vectors


class FakeClaudeClient:
    def __init__(self, tool_input: dict[str, Any]) -> None:
        self.tool_input = tool_input
        self.messages = self

    async def create(self, **kwargs: Any) -> Any:
        block = SimpleNamespace(type="tool_use", name="structured_output", input=self.tool_input)
        usage = SimpleNamespace(input_tokens=100, output_tokens=30)
        return SimpleNamespace(content=[block], usage=usage)


def _article_html(title: str, body: str) -> str:
    return (
        f"<html><body><article id='article-body' class='article-body'>"
        f"<h1 class='post-title'>{title}</h1><p>{body}</p>"
        f"</article></body></html>"
    )


async def test_refresh_removes_deleted_url_and_replaces_changed_article(tmp_path: Path) -> None:
    db_file = tmp_path / "brain.db"
    chroma_dir = tmp_path / "chroma"
    raw_dir = tmp_path / "raw"
    await init_db(db_file)

    embedder = FakeEmbedder()
    settings = Settings(
        db_path=str(db_file),
        chroma_dir=str(chroma_dir),
        crawl_delay=0.0,
        concurrency=1,
        min_retrieval_score=0.01,
    )

    url_keep = "https://support.brilliantdirectories.com/support/solutions/articles/1-alpha"
    url_drop = "https://support.brilliantdirectories.com/support/solutions/articles/2-beta"

    phase = 1

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.url.path == "/support/sitemap.xml":
            if phase == 1:
                xml = f"""<urlset>
                    <url><loc>{url_keep}</loc><lastmod>2026-01-01</lastmod></url>
                    <url><loc>{url_drop}</loc><lastmod>2026-01-01</lastmod></url>
                </urlset>"""
            else:
                xml = f"""<urlset>
                    <url><loc>{url_keep}</loc><lastmod>2026-02-01</lastmod></url>
                </urlset>"""
            return httpx.Response(200, text=xml)
        if request.url.path == "/support/solutions/articles/1-alpha":
            body = "alphaoldtoken guide" if phase == 1 else "updatednewtoken guide"
            return httpx.Response(200, text=_article_html("Alpha Guide", body))
        if request.url.path == "/support/solutions/articles/2-beta":
            return httpx.Response(200, text=_article_html("Beta Guide", "betaremovetoken guide"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        s1 = await refresh_kb(client, settings, embedder, raw_dir=raw_dir)
        assert s1.added == 2

        phase = 2
        s2 = await refresh_kb(client, settings, embedder, raw_dir=raw_dir)

    assert s2.removed == 1
    assert s2.updated == 1

    # Removed URL disappears from search
    beta_results = await hybrid_search("betaremovetoken", db_file, chroma_dir, embedder, k=5)
    assert all(r.page_url != url_drop for r in beta_results)

    # Changed article replaced old chunks
    old_results = await hybrid_search("alphaoldtoken", db_file, chroma_dir, embedder, k=5)
    assert all("alphaoldtoken" not in r.text for r in old_results)
    new_results = await hybrid_search("updatednewtoken", db_file, chroma_dir, embedder, k=5)
    assert any("updatednewtoken" in r.text for r in new_results)


async def test_expert_answer_found_by_ask_and_ranks_above_tied_normal(tmp_path: Path) -> None:
    db_file = tmp_path / "brain.db"
    chroma_dir = tmp_path / "chroma"
    await init_db(db_file)
    embedder = FakeEmbedder()
    settings = Settings(llm_provider="anthropic", db_path=str(db_file), chroma_dir=str(chroma_dir), min_retrieval_score=0.01)

    # Create an open expert task via low-score /ask
    res1 = await answer_question("How do I configure custom SSO?", embedder=embedder, settings=settings)
    assert res1.can_answer is False
    assert res1.expert_task_id is not None

    open_tasks = await list_open_expert_tasks(db_file)
    assert len(open_tasks) == 1

    # Answer the expert task
    ans_res = await answer_expert_task(
        task_id=res1.expert_task_id,
        answer="Enable the SSO add-on in Settings -> Integrations.",
        db_path=db_file,
        chroma_dir=chroma_dir,
        embedder=embedder,
    )
    assert ans_res.status == "answered"
    assert await list_open_expert_tasks(db_file) == []

    # Ask the same question again; expert chunk should be retrieved and answered
    expert_url = f"expert://task/{res1.expert_task_id}"
    fake_claude = FakeClaudeClient(
        {
            "answer": "Enable the SSO add-on in Settings -> Integrations.",
            "can_answer": True,
            "confidence": 0.95,
            "citations": [{"page_url": expert_url, "title": "Expert Answer"}],
        }
    )
    res2 = await answer_question(
        "How do I configure custom SSO?",
        embedder=embedder,
        settings=settings,
        claude_client=fake_claude,
    )
    assert res2.can_answer is True
    assert res2.citations[0].page_url == expert_url

    # Also verify tie-breaking: add a normal chunk with identical text tokens and confirm expert ranks #1
    with sqlite3.connect(db_file) as conn:
        conn.execute("INSERT INTO pages (url, status) VALUES ('https://example.com/sso', 'done')")
        conn.execute(
            "INSERT INTO articles (url, kind, title, breadcrumb, body_markdown, content_hash, parsed_at) "
            "VALUES ('https://example.com/sso', 'article', 'Normal SSO', '[]', 'sso', 'h', '2026-01-01')"
        )
        conn.commit()
    hits = await hybrid_search("custom SSO", db_file, chroma_dir, embedder, k=5)
    assert hits[0].page_url == expert_url
