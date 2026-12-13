# Why: downloads article screenshots politely, deduplicates by sha256, captions them
# via the configured vision model, and indexes image chunks into FTS5 and ChromaDB.

import argparse
import asyncio
import hashlib
import mimetypes
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel

from app.config import BASE_DIR, Settings, get_settings
from app.crawler import build_user_agent
from app.db import init_db
from app.llm import call_claude
from app.search import ChromaDefaultEmbedder, Embedder, get_chroma_collection

PROMPT_VERSION = "v1"
VISION_PROMPT_PATH = BASE_DIR / "prompts" / PROMPT_VERSION / "vision.md"
MIN_IMAGE_BYTES = 5 * 1024


class VisionOutput(BaseModel):
    caption: str
    ui_text: str


@dataclass
class VisionSummary:
    count: int = 0
    duplicates: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0


def _get_uncaptioned_images_sync(db_path: str | Path, limit: int | None) -> list[tuple[int, str, str, str]]:
    sql = """
        SELECT i.id, i.page_url, i.image_url, COALESCE(i.alt, '')
        FROM images i
        LEFT JOIN pages p ON p.url = i.page_url
        WHERE i.caption IS NULL
          AND COALESCE(p.status, '') != 'deleted'
        ORDER BY i.id
    """
    params: tuple[int, ...] = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (limit,)
    with sqlite3.connect(db_path) as conn:
        return conn.execute(sql, params).fetchall()


def _find_caption_by_local_path_sync(db_path: str | Path, local_path: str) -> tuple[str, str] | None:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT i.caption, COALESCE(c.text, i.caption)
            FROM images i
            LEFT JOIN chunks c ON c.image_url = i.image_url AND c.kind = 'image'
            WHERE i.local_path = ? AND i.caption IS NOT NULL AND i.caption != ''
            LIMIT 1
            """,
            (local_path,),
        ).fetchone()
    if row:
        return str(row[0]), str(row[1])
    return None


def _save_skipped_image_sync(db_path: str | Path, image_id: int) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE images SET caption = '' WHERE id = ?", (image_id,))
        conn.commit()


def _save_captioned_image_sync(
    db_path: str | Path,
    chroma_dir: str | Path,
    embedder: Embedder,
    image_id: int,
    page_url: str,
    image_url: str,
    local_path: str,
    caption: str,
    chunk_text: str,
) -> int:
    created_at = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE images SET local_path = ?, caption = ? WHERE id = ?",
            (local_path, caption, image_id),
        )
        cur = conn.execute(
            """
            INSERT INTO chunks (
                page_url, kind, heading, text, image_url, position,
                embedding_model, chunker_version, content_hash, created_at
            )
            VALUES (?, 'image', '', ?, ?, 0, ?, 'vision-v1', NULL, ?)
            """,
            (page_url, chunk_text, image_url, embedder.name, created_at),
        )
        chunk_id = int(cur.lastrowid)  # type: ignore[arg-type]
        conn.execute(
            "INSERT INTO chunks_fts (chunk_id, text) VALUES (?, ?)",
            (chunk_id, chunk_text),
        )
        conn.commit()

    vector = embedder.embed([chunk_text])[0]
    collection = get_chroma_collection(chroma_dir)
    collection.upsert(
        ids=[str(chunk_id)],
        embeddings=[vector],
        documents=[chunk_text],
        metadatas=[{"page_url": page_url, "image_url": image_url, "kind": "image"}],
    )
    return chunk_id


def _guess_mime_and_ext(url: str, content_type: str | None) -> tuple[str, str]:
    mime = (content_type or "").split(";")[0].strip().lower()
    if not mime.startswith("image/"):
        guessed, _ = mimetypes.guess_type(urlparse(url).path)
        mime = guessed if (guessed and guessed.startswith("image/")) else "image/png"
    ext = mimetypes.guess_extension(mime) or ".png"
    return mime, ext


async def process_images(
    http_client: httpx.AsyncClient,
    settings: Settings,
    embedder: Embedder,
    limit: int | None = None,
    min_bytes: int = MIN_IMAGE_BYTES,
    llm_client: Any | None = None,
) -> VisionSummary:
    started = time.monotonic()
    summary = VisionSummary()
    rows = await asyncio.to_thread(_get_uncaptioned_images_sync, settings.db_path, limit)
    if not rows:
        return summary

    images_dir = Path(settings.data_dir) / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    system_prompt = VISION_PROMPT_PATH.read_text(encoding="utf-8")

    queue: asyncio.Queue[tuple[int, str, str, str]] = asyncio.Queue()
    for row in rows:
        queue.put_nowait(row)

    seen_hashes: dict[str, tuple[str, str]] = {}
    lock = asyncio.Lock()
    processed = 0
    total = len(rows)

    async def worker() -> None:
        nonlocal processed
        while True:
            try:
                image_id, page_url, image_url, alt = queue.get_nowait()
            except asyncio.QueueEmpty:
                return

            try:
                if settings.crawl_delay > 0:
                    await asyncio.sleep(settings.crawl_delay)

                resp = await http_client.get(image_url)
                resp.raise_for_status()
                img_bytes = resp.content
                if len(img_bytes) < min_bytes:
                    await asyncio.to_thread(_save_skipped_image_sync, settings.db_path, image_id)
                    continue

                img_hash = hashlib.sha256(img_bytes).hexdigest()
                mime_type, ext = _guess_mime_and_ext(image_url, resp.headers.get("content-type"))
                local_file = images_dir / f"{img_hash}{ext}"
                if not local_file.exists():
                    await asyncio.to_thread(local_file.write_bytes, img_bytes)
                local_path_str = str(local_file)

                cached: tuple[str, str] | None = None
                async with lock:
                    cached = seen_hashes.get(img_hash)
                if cached is None:
                    cached = await asyncio.to_thread(
                        _find_caption_by_local_path_sync, settings.db_path, local_path_str
                    )

                if cached is not None:
                    caption, chunk_text = cached
                    async with lock:
                        summary.duplicates += 1
                else:
                    user_content = [
                        {"type": "text", "text": f"Article URL: {page_url}\nImage alt text: {alt}"},
                        {"type": "image_bytes", "data": img_bytes, "mime_type": mime_type},
                    ]
                    out, meta = await call_claude(
                        task="vision",
                        model=settings.vision_model,
                        system=system_prompt,
                        messages=[{"role": "user", "content": user_content}],
                        output_model=VisionOutput,
                        prompt_version=PROMPT_VERSION,
                        db_path=settings.db_path,
                        client=llm_client,
                        settings=settings,
                    )
                    caption = out.caption.strip()
                    chunk_text = f"{caption}\nUI text: {out.ui_text.strip()}".strip()
                    async with lock:
                        summary.cost_usd = round(summary.cost_usd + meta.cost_usd, 6)
                        seen_hashes[img_hash] = (caption, chunk_text)

                await asyncio.to_thread(
                    _save_captioned_image_sync,
                    settings.db_path,
                    settings.chroma_dir,
                    embedder,
                    image_id,
                    page_url,
                    image_url,
                    local_path_str,
                    caption,
                    chunk_text,
                )
                async with lock:
                    summary.count += 1
            except Exception:
                await asyncio.to_thread(_save_skipped_image_sync, settings.db_path, image_id)
            finally:
                async with lock:
                    processed += 1
                    if processed % 25 == 0:
                        print(f"captioned {processed}/{total}", flush=True)
                queue.task_done()

    worker_count = max(1, settings.concurrency)
    await asyncio.gather(*(worker() for _ in range(worker_count)))
    summary.seconds = round(time.monotonic() - started, 2)
    return summary


async def run_cli(limit: int | None) -> VisionSummary:
    settings = get_settings()
    await init_db(settings.db_path)
    embedder = ChromaDefaultEmbedder(name=settings.embedding_model)
    headers = {"User-Agent": build_user_agent(settings)}
    async with httpx.AsyncClient(headers=headers, timeout=30.0, follow_redirects=True) as client:
        summary = await process_images(client, settings, embedder, limit=limit)
    print(
        f"Summary: count={summary.count} duplicates={summary.duplicates} "
        f"cost=${summary.cost_usd:.6f} seconds={summary.seconds:.2f}"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Vision captioner for Task 1 Knowledge Brain")
    parser.add_argument("--limit", type=int, default=None, help="Max uncaptioned images to process")
    args = parser.parse_args()
    asyncio.run(run_cli(args.limit))


if __name__ == "__main__":
    main()
