# Why: incrementally syncs the Knowledge Brain with the live sitemap by reusing
# crawler, parser, and indexer, and purging removed URLs from FTS and Chroma.

import argparse
import asyncio
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.config import Settings, get_settings
from app.crawler import (
    DEFAULT_RAW_DIR,
    SITEMAP_URL,
    TARGET_HOST,
    _parse_sitemap_xml,
    _upsert_pages_sync,
    build_user_agent,
    crawl,
)
from app.db import init_db
from app.indexer import _delete_old_chunks_sync, _get_existing_chunk_meta_sync, index_articles
from app.parser import parse_pages
from app.search import ChromaDefaultEmbedder, Embedder


@dataclass
class RefreshSummary:
    added: int = 0
    updated: int = 0
    removed: int = 0
    unchanged: int = 0
    seconds: float = 0.0


def _snapshot_pages_sync(db_path: str | Path) -> dict[str, tuple[str | None, str | None, str]]:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT url, lastmod, content_hash, status FROM pages").fetchall()
    return {url: (lastmod, content_hash, status) for url, lastmod, content_hash, status in rows}


def _mark_pending_sync(db_path: str | Path, urls: list[str]) -> None:
    if not urls:
        return
    with sqlite3.connect(db_path) as conn:
        conn.executemany("UPDATE pages SET status = 'pending' WHERE url = ?", [(u,) for u in urls])
        conn.commit()


def mark_url_deleted_sync(db_path: str | Path, chroma_dir: str | Path, url: str) -> None:
    old_meta = _get_existing_chunk_meta_sync(db_path, url)
    old_ids = [int(row[0]) for row in old_meta]
    if old_ids:
        _delete_old_chunks_sync(db_path, chroma_dir, url, old_ids)
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE pages SET status = 'deleted' WHERE url = ?", (url,))
        conn.commit()


async def _collect_sitemap_entries(
    client: httpx.AsyncClient,
    sitemap_url: str = SITEMAP_URL,
) -> list[tuple[str, str | None]]:
    visited: set[str] = set()
    queue: list[str] = [sitemap_url]
    entries: list[tuple[str, str | None]] = []

    while queue:
        current = queue.pop(0)
        if current in visited:
            continue
        visited.add(current)
        resp = await client.get(current)
        resp.raise_for_status()
        nested, urls = _parse_sitemap_xml(resp.text)
        queue.extend(nested)
        for loc, lastmod in urls:
            if urlparse(loc).netloc.lower() == TARGET_HOST:
                entries.append((loc, lastmod))
    return entries


async def refresh_kb(
    client: httpx.AsyncClient,
    settings: Settings,
    embedder: Embedder,
    raw_dir: Path = DEFAULT_RAW_DIR,
    sitemap_url: str = SITEMAP_URL,
) -> RefreshSummary:
    started = time.monotonic()
    before_pages = await asyncio.to_thread(_snapshot_pages_sync, settings.db_path)
    entries = await _collect_sitemap_entries(client, sitemap_url)

    current_urls = {url for url, _ in entries}
    new_entries: list[tuple[str, str | None]] = []
    changed_lastmod_urls: list[str] = []

    for url, lastmod in entries:
        if url not in before_pages:
            new_entries.append((url, lastmod))
        else:
            old_lastmod, _, old_status = before_pages[url]
            if old_status != "done" or (lastmod is not None and lastmod != old_lastmod):
                changed_lastmod_urls.append(url)

    if entries:
        await asyncio.to_thread(_upsert_pages_sync, settings.db_path, entries)
    if changed_lastmod_urls:
        await asyncio.to_thread(_mark_pending_sync, settings.db_path, changed_lastmod_urls)

    removed_urls = [
        url
        for url, (_, _, status) in before_pages.items()
        if url not in current_urls and status != "deleted"
    ]
    for url in removed_urls:
        await asyncio.to_thread(mark_url_deleted_sync, settings.db_path, settings.chroma_dir, url)

    await crawl(client, settings, raw_dir=raw_dir)
    await parse_pages(settings.db_path, raw_dir=raw_dir)
    await index_articles(settings.db_path, settings.chroma_dir, embedder)

    after_pages = await asyncio.to_thread(_snapshot_pages_sync, settings.db_path)
    updated_count = sum(
        1
        for url in changed_lastmod_urls
        if url in before_pages and url in after_pages and after_pages[url][1] != before_pages[url][1]
    )
    added_count = len(new_entries)
    removed_count = len(removed_urls)
    unchanged_count = max(0, len(current_urls) - added_count - updated_count)

    return RefreshSummary(
        added=added_count,
        updated=updated_count,
        removed=removed_count,
        unchanged=unchanged_count,
        seconds=round(time.monotonic() - started, 2),
    )


async def run_refresh_job() -> RefreshSummary:
    settings = get_settings()
    await init_db(settings.db_path)
    embedder = ChromaDefaultEmbedder(name=settings.embedding_model)
    headers = {"User-Agent": build_user_agent(settings)}
    async with httpx.AsyncClient(headers=headers, timeout=30.0, follow_redirects=True) as client:
        return await refresh_kb(client, settings, embedder)


def main() -> None:
    parser = argparse.ArgumentParser(description="Incremental refresh for Task 1 Knowledge Brain")
    parser.parse_args()
    summary = asyncio.run(run_refresh_job())
    print(
        f"Summary: added={summary.added} updated={summary.updated} "
        f"removed={summary.removed} unchanged={summary.unchanged} seconds={summary.seconds:.2f}"
    )


if __name__ == "__main__":
    main()
