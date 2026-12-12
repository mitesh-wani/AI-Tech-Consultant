# Why politeness matters: we identify ourselves with a clear User-Agent, obey robots.txt,
# cap concurrency and per-worker delay, and back off with jitter (and Retry-After) on 429/5xx
# so we never overload support.brilliantdirectories.com.

import argparse
import asyncio
import hashlib
import logging
import sqlite3
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from app.config import Settings, get_settings
from app.db import init_db

logger = logging.getLogger(__name__)

TARGET_HOST = "support.brilliantdirectories.com"
SITEMAP_URL = f"https://{TARGET_HOST}/support/sitemap.xml"
ROBOTS_URL = f"https://{TARGET_HOST}/robots.txt"
DEFAULT_RAW_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"


class RetryableHTTPError(Exception):
    """Raised on 429 or 5xx responses so tenacity can retry with optional Retry-After."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass
class CrawlSummary:
    done: int = 0
    failed: int = 0
    skipped: int = 0
    seconds: float = 0.0


def build_user_agent(settings: Settings) -> str:
    return f"CapstoneKBBot/1.0 (contact: {settings.crawler_contact_email})"


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse_sitemap_xml(xml_text: str) -> tuple[list[str], list[tuple[str, str | None]]]:
    """Return (nested_sitemap_urls, [(page_url, lastmod), ...]) from XML."""
    root = ET.fromstring(xml_text)
    root_name = _local_tag(root.tag)
    nested_sitemaps: list[str] = []
    urls: list[tuple[str, str | None]] = []

    if root_name == "sitemapindex":
        for child in root:
            if _local_tag(child.tag) == "sitemap":
                loc = next(
                    (c.text.strip() for c in child if _local_tag(c.tag) == "loc" and c.text),
                    None,
                )
                if loc:
                    nested_sitemaps.append(loc)
    elif root_name == "urlset":
        for child in root:
            if _local_tag(child.tag) == "url":
                loc: str | None = None
                lastmod: str | None = None
                for field in child:
                    name = _local_tag(field.tag)
                    if name == "loc" and field.text:
                        loc = field.text.strip()
                    elif name == "lastmod" and field.text:
                        lastmod = field.text.strip()
                if loc:
                    urls.append((loc, lastmod))

    return nested_sitemaps, urls


def _upsert_pages_sync(db_path: str | Path, entries: list[tuple[str, str | None]]) -> int:
    with sqlite3.connect(db_path) as conn:
        conn.executemany(
            """
            INSERT INTO pages (url, lastmod, status)
            VALUES (?, ?, 'pending')
            ON CONFLICT(url) DO UPDATE SET
                lastmod = excluded.lastmod,
                status = CASE WHEN pages.status = 'done' THEN 'done' ELSE 'pending' END
            """,
            entries,
        )
        conn.commit()
    return len(entries)


async def fetch_sitemap(
    client: httpx.AsyncClient,
    db_path: str | Path,
    sitemap_url: str = SITEMAP_URL,
) -> int:
    """Fetch sitemap (or sitemap index), filter to TARGET_HOST, and upsert as pending."""
    visited: set[str] = set()
    queue: list[str] = [sitemap_url]
    collected: list[tuple[str, str | None]] = []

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
                collected.append((loc, lastmod))

    if not collected:
        return 0
    return await asyncio.to_thread(_upsert_pages_sync, db_path, collected)


async def load_robots_parser(
    client: httpx.AsyncClient,
    robots_url: str = ROBOTS_URL,
) -> RobotFileParser:
    rp = RobotFileParser()
    rp.set_url(robots_url)
    try:
        resp = await client.get(robots_url)
        if resp.status_code == 200:
            rp.parse(resp.text.splitlines())
        else:
            rp.allow_all = True
    except httpx.HTTPError:
        rp.allow_all = True
    return rp


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value.strip()))
    except ValueError:
        return None


def _wait_with_retry_after(retry_state: RetryCallState) -> float:
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    if isinstance(exc, RetryableHTTPError) and exc.retry_after is not None:
        return exc.retry_after
    return wait_exponential_jitter(initial=1.0, max=30.0)(retry_state)


async def _fetch_with_retry(client: httpx.AsyncClient, url: str) -> httpx.Response:
    async for attempt in AsyncRetrying(
        stop=stop_after_attempt(5),
        wait=_wait_with_retry_after,
        retry=retry_if_exception_type(
            (RetryableHTTPError, httpx.TimeoutException, httpx.TransportError)
        ),
        reraise=True,
    ):
        with attempt:
            resp = await client.get(url)
            if resp.status_code == 429 or 500 <= resp.status_code < 600:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                raise RetryableHTTPError(
                    f"HTTP {resp.status_code} for {url}",
                    retry_after=retry_after,
                )
            resp.raise_for_status()
            return resp
    raise RuntimeError(f"Unreachable retry state for {url}")


def _get_pending_urls_sync(db_path: str | Path, limit: int | None) -> list[str]:
    sql = "SELECT url FROM pages WHERE status IN ('pending', 'failed') ORDER BY url"
    params: tuple[int, ...] = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (limit,)
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [row[0] for row in rows]


def _mark_done_sync(
    db_path: str | Path,
    url: str,
    content_hash: str,
    last_fetched: str,
) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            UPDATE pages
            SET status = 'done', content_hash = ?, last_fetched = ?, error = NULL
            WHERE url = ?
            """,
            (content_hash, last_fetched, url),
        )
        conn.commit()


def _mark_failed_sync(db_path: str | Path, url: str, error: str) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE pages SET status = 'failed', error = ? WHERE url = ?",
            (error[:1000], url),
        )
        conn.commit()


async def crawl(
    client: httpx.AsyncClient,
    settings: Settings,
    raw_dir: Path = DEFAULT_RAW_DIR,
    limit: int | None = None,
) -> CrawlSummary:
    """Process pending/failed pages with a polite asyncio worker pool."""
    started = time.monotonic()
    summary = CrawlSummary()
    user_agent = build_user_agent(settings)
    robots = await load_robots_parser(client)
    urls = await asyncio.to_thread(_get_pending_urls_sync, settings.db_path, limit)

    if not urls:
        summary.seconds = time.monotonic() - started
        return summary

    raw_dir.mkdir(parents=True, exist_ok=True)
    queue: asyncio.Queue[str] = asyncio.Queue()
    for url in urls:
        queue.put_nowait(url)

    lock = asyncio.Lock()
    processed = 0

    async def worker() -> None:
        nonlocal processed
        while True:
            try:
                url = queue.get_nowait()
            except asyncio.QueueEmpty:
                return

            try:
                if not robots.can_fetch(user_agent, url):
                    logger.info("Skipping disallowed URL per robots.txt: %s", url)
                    async with lock:
                        summary.skipped += 1
                        processed += 1
                        if processed % 10 == 0:
                            print(f"Progress: {processed}/{len(urls)} pages processed")
                    continue

                if settings.crawl_delay > 0:
                    await asyncio.sleep(settings.crawl_delay)

                resp = await _fetch_with_retry(client, url)
                url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()
                content_hash = hashlib.sha256(resp.content).hexdigest()
                html_path = raw_dir / f"{url_hash}.html"
                await asyncio.to_thread(html_path.write_bytes, resp.content)
                last_fetched = datetime.now(timezone.utc).isoformat()
                await asyncio.to_thread(
                    _mark_done_sync, settings.db_path, url, content_hash, last_fetched
                )
                async with lock:
                    summary.done += 1
            except Exception as exc:
                logger.warning("Failed crawling %s: %s", url, exc)
                await asyncio.to_thread(_mark_failed_sync, settings.db_path, url, str(exc))
                async with lock:
                    summary.failed += 1
            finally:
                async with lock:
                    processed += 1
                    if processed % 10 == 0:
                        print(f"Progress: {processed}/{len(urls)} pages processed")
                queue.task_done()

    worker_count = max(1, settings.concurrency)
    await asyncio.gather(*(worker() for _ in range(worker_count)))
    summary.seconds = time.monotonic() - started
    return summary


async def run_cli(limit: int | None) -> CrawlSummary:
    settings = get_settings()
    await init_db(settings.db_path)
    headers = {"User-Agent": build_user_agent(settings)}
    async with httpx.AsyncClient(headers=headers, timeout=30.0, follow_redirects=True) as client:
        await fetch_sitemap(client, settings.db_path)
        summary = await crawl(client, settings, limit=limit)
    print(
        f"Summary: done={summary.done} failed={summary.failed} "
        f"skipped={summary.skipped} seconds={summary.seconds:.2f}"
    )
    return summary


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Polite crawler for Task 1 Knowledge Brain")
    parser.add_argument("--limit", type=int, default=None, help="Max pages to process")
    args = parser.parse_args()
    asyncio.run(run_cli(args.limit))


if __name__ == "__main__":
    main()
