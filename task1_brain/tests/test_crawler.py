# Why: verifies sitemap index parsing, resume behavior, 429 retries, and robots.txt rules offline.

import hashlib
import logging
import sqlite3
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.crawler import build_user_agent, crawl, fetch_sitemap
from app.db import init_db


def _make_settings(db_path: Path) -> Settings:
    return Settings(
        crawl_delay=0.0,
        concurrency=2,
        crawler_contact_email="test@example.com",
        db_path=str(db_path),
    )


async def test_sitemap_index_parsing(tmp_path: Path) -> None:
    db_file = tmp_path / "brain.db"
    await init_db(db_file)

    sitemap_index = """<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://support.brilliantdirectories.com/support/sitemap-1.xml</loc></sitemap>
    </sitemapindex>"""

    child_sitemap = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://support.brilliantdirectories.com/a</loc><lastmod>2026-01-01</lastmod></url>
      <url><loc>https://otherdomain.com/ignored</loc><lastmod>2026-01-01</lastmod></url>
    </urlset>"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/support/sitemap.xml":
            return httpx.Response(200, text=sitemap_index)
        if request.url.path == "/support/sitemap-1.xml":
            return httpx.Response(200, text=child_sitemap)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        count = await fetch_sitemap(client, db_file)

    assert count == 1
    with sqlite3.connect(db_file) as conn:
        rows = conn.execute("SELECT url, lastmod, status FROM pages").fetchall()
    assert rows == [("https://support.brilliantdirectories.com/a", "2026-01-01", "pending")]


async def test_resume_skips_done_pages(tmp_path: Path) -> None:
    db_file = tmp_path / "brain.db"
    raw_dir = tmp_path / "raw"
    await init_db(db_file)
    settings = _make_settings(db_file)

    done_url = "https://support.brilliantdirectories.com/done-page"
    pending_url = "https://support.brilliantdirectories.com/new-page"

    with sqlite3.connect(db_file) as conn:
        conn.execute(
            "INSERT INTO pages (url, status, content_hash) VALUES (?, 'done', 'abc123')",
            (done_url,),
        )
        conn.commit()

    sitemap = f"""<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>{done_url}</loc><lastmod>2026-02-01</lastmod></url>
      <url><loc>{pending_url}</loc><lastmod>2026-02-01</lastmod></url>
    </urlset>"""

    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        if request.url.path == "/support/sitemap.xml":
            return httpx.Response(200, text=sitemap)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.url.path == "/new-page":
            return httpx.Response(200, text="<html><body>Hello</body></html>")
        return httpx.Response(404)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        headers={"User-Agent": build_user_agent(settings)},
    ) as client:
        await fetch_sitemap(client, db_file)
        summary = await crawl(client, settings, raw_dir=raw_dir)

    assert summary.done == 1
    assert done_url not in requested_urls
    expected_file = raw_dir / f"{hashlib.sha256(pending_url.encode('utf-8')).hexdigest()}.html"
    assert expected_file.exists()


async def test_retry_after_429(tmp_path: Path) -> None:
    db_file = tmp_path / "brain.db"
    raw_dir = tmp_path / "raw"
    await init_db(db_file)
    settings = _make_settings(db_file)

    target_url = "https://support.brilliantdirectories.com/rate-limited"
    with sqlite3.connect(db_file) as conn:
        conn.execute("INSERT INTO pages (url, status) VALUES (?, 'pending')", (target_url,))
        conn.commit()

    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.url.path == "/rate-limited":
            attempts += 1
            if attempts == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            return httpx.Response(200, text="<html>Recovered</html>")
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        summary = await crawl(client, settings, raw_dir=raw_dir)

    assert attempts == 2
    assert summary.done == 1
    assert summary.failed == 0
    with sqlite3.connect(db_file) as conn:
        status = conn.execute("SELECT status FROM pages WHERE url = ?", (target_url,)).fetchone()[0]
    assert status == "done"


async def test_robots_txt_disallow(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    db_file = tmp_path / "brain.db"
    raw_dir = tmp_path / "raw"
    await init_db(db_file)
    settings = _make_settings(db_file)

    blocked_url = "https://support.brilliantdirectories.com/private/secret"
    allowed_url = "https://support.brilliantdirectories.com/public/article"
    with sqlite3.connect(db_file) as conn:
        conn.execute("INSERT INTO pages (url, status) VALUES (?, 'pending')", (blocked_url,))
        conn.execute("INSERT INTO pages (url, status) VALUES (?, 'pending')", (allowed_url,))
        conn.commit()

    fetched_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
        fetched_paths.append(request.url.path)
        return httpx.Response(200, text="<html>Public</html>")

    with caplog.at_level(logging.INFO):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            summary = await crawl(client, settings, raw_dir=raw_dir)

    assert summary.skipped == 1
    assert summary.done == 1
    assert "/private/secret" not in fetched_paths
    assert "/public/article" in fetched_paths
    assert "Skipping disallowed URL per robots.txt" in caplog.text
