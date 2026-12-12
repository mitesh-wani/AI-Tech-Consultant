# Why: turns raw Freshdesk HTML into clean, structured markdown and image metadata for indexing.
# Only "article" pages will be searched later; folder and category pages are used only to build breadcrumbs.

import argparse
import asyncio
import hashlib
import json
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urljoin

from pydantic import BaseModel
from selectolax.lexbor import LexborHTMLParser, LexborNode

from app.config import get_settings
from app.db import init_db

DEFAULT_RAW_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"
SKIP_TAGS = {"script", "style", "nav", "footer", "noscript", "svg"}
BLOCK_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "ul", "ol", "table", "pre", "blockquote"}
ICON_HINTS = ("icon", "emoji", "smiley", "pixel", "spacer", "1x1", "tracking", "badge", "favicon")


class ParsedImage(BaseModel):
    src: str
    alt: str
    position: int


class ParsedPage(BaseModel):
    url: str
    kind: Literal["article", "folder", "category", "other"]
    title: str
    breadcrumb: list[str]
    body_markdown: str
    images: list[ParsedImage]
    updated_text: str | None = None


@dataclass
class ParseSummary:
    parsed: int = 0
    skipped: int = 0
    empty: int = 0
    seconds: float = 0.0


def _clean_text(text: str) -> str:
    return " ".join(text.replace("\xa0", " ").split())


def _detect_kind(url: str, tree: LexborHTMLParser) -> Literal["article", "folder", "category", "other"]:
    if "/support/solutions/articles/" in url or tree.css_first("article#article-body") is not None:
        return "article"
    if "/support/solutions/folders/" in url:
        return "folder"
    if re.search(r"/support/solutions/\d+/?$", url):
        return "category"
    return "other"


def _extract_title(tree: LexborHTMLParser) -> str:
    for selector in ("h1.post-title", "h2.post-title", "h1", "title"):
        node = tree.css_first(selector)
        if node:
            text = _clean_text(node.text(strip=True))
            if text:
                return text
    return ""


def _extract_breadcrumb(tree: LexborHTMLParser) -> list[str]:
    crumbs: list[str] = []
    for link in tree.css(".breadcrumb a"):
        text = _clean_text(link.text(strip=True))
        if not text or text.lower() in {"solution home", "solution center home"}:
            continue
        crumbs.append(text)
    return crumbs


def _extract_updated_text(tree: LexborHTMLParser) -> str | None:
    for selector in (".modified-on", "[class*='modified']", "[class*='updated']", "time"):
        node = tree.css_first(selector)
        if node:
            text = _clean_text(node.text(strip=True))
            if text:
                return text
    return None


def _is_tiny_or_ignored_image(node: LexborNode, abs_src: str, alt: str) -> bool:
    lower_src = abs_src.lower()
    if lower_src.startswith("data:") or lower_src.endswith(".ico"):
        return True
    if any(hint in lower_src for hint in ICON_HINTS):
        return True

    classes = (node.attributes.get("class") or "").lower()
    if any(hint in classes for hint in ("emoji", "icon", "avatar", "pixel")):
        return True

    for attr in ("width", "height"):
        raw = node.attributes.get(attr)
        if raw and raw.isdigit() and int(raw) < 24:
            return True

    style = (node.attributes.get("style") or "").lower()
    for match in re.findall(r"(?:width|height)\s*:\s*(\d+)px", style):
        if int(match) < 24:
            return True

    if alt and len(alt) <= 2 and ord(alt[0]) > 127:
        return True
    return False


def _extract_images(container: LexborNode | None, base_url: str) -> list[ParsedImage]:
    if container is None:
        return []
    images: list[ParsedImage] = []
    for node in container.css("img"):
        src = (node.attributes.get("src") or "").strip()
        if not src:
            continue
        abs_src = urljoin(base_url, src)
        alt = _clean_text(node.attributes.get("alt") or "")
        if _is_tiny_or_ignored_image(node, abs_src, alt):
            continue
        images.append(ParsedImage(src=abs_src, alt=alt, position=len(images)))
    return images


def _collect_markdown(node: LexborNode, blocks: list[str]) -> None:
    tag = (node.tag or "").lower()
    if tag in SKIP_TAGS:
        return
    classes = node.attributes.get("class") or ""
    if "the-article-link" in classes:
        return

    if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        text = _clean_text(node.text(strip=True))
        if text:
            blocks.append(f"{'#' * int(tag[1])} {text}")
        return

    if tag in {"ul", "ol"}:
        items: list[str] = []
        for idx, child in enumerate(node.iter(), start=1):
            if (child.tag or "").lower() == "li":
                item_text = _clean_text(child.text(strip=True))
                if item_text:
                    prefix = f"{idx}." if tag == "ol" else "-"
                    items.append(f"{prefix} {item_text}")
        if items:
            blocks.append("\n".join(items))
        return

    if tag == "table":
        rows: list[str] = []
        for tr in node.css("tr"):
            cells = [_clean_text(c.text(strip=True)) for c in tr.css("th, td")]
            if any(cells):
                rows.append(" | ".join(cells))
        if rows:
            blocks.append("\n".join(rows))
        return

    if tag in {"p", "pre", "blockquote"}:
        text = _clean_text(node.text(strip=True))
        if text:
            blocks.append(text)
        return

    has_block_child = any((c.tag or "").lower() in BLOCK_TAGS for c in node.iter())
    if has_block_child or tag in {"div", "section", "article", "main", "body"}:
        for child in node.iter():
            _collect_markdown(child, blocks)
    else:
        text = _clean_text(node.text(strip=True))
        if text:
            blocks.append(text)


def parse_html(url: str, html: str) -> ParsedPage:
    tree = LexborHTMLParser(html)
    kind = _detect_kind(url, tree)
    title = _extract_title(tree)
    breadcrumb = _extract_breadcrumb(tree)
    updated_text = _extract_updated_text(tree)

    body_node = tree.css_first("article#article-body") if kind == "article" else None
    blocks: list[str] = []
    if body_node is not None:
        _collect_markdown(body_node, blocks)

    images = _extract_images(body_node, url)
    return ParsedPage(
        url=url,
        kind=kind,
        title=title,
        breadcrumb=breadcrumb,
        body_markdown="\n\n".join(blocks),
        images=images,
        updated_text=updated_text,
    )


def _get_done_pages_sync(db_path: str | Path, limit: int | None) -> list[tuple[str, str | None]]:
    sql = "SELECT url, content_hash FROM pages WHERE status = 'done' ORDER BY url"
    params: tuple[int, ...] = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (limit,)
    with sqlite3.connect(db_path) as conn:
        return conn.execute(sql, params).fetchall()


def _existing_article_hash_sync(db_path: str | Path, url: str) -> str | None:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT content_hash FROM articles WHERE url = ?", (url,)).fetchone()
    return row[0] if row else None


def _upsert_parsed_sync(
    db_path: str | Path,
    parsed: ParsedPage,
    content_hash: str | None,
    parsed_at: str,
) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO articles (url, kind, title, breadcrumb, body_markdown, content_hash, parsed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(url) DO UPDATE SET
                kind = excluded.kind,
                title = excluded.title,
                breadcrumb = excluded.breadcrumb,
                body_markdown = excluded.body_markdown,
                content_hash = excluded.content_hash,
                parsed_at = excluded.parsed_at
            """,
            (
                parsed.url,
                parsed.kind,
                parsed.title,
                json.dumps(parsed.breadcrumb),
                parsed.body_markdown,
                content_hash,
                parsed_at,
            ),
        )
        conn.execute("DELETE FROM images WHERE page_url = ?", (parsed.url,))
        conn.executemany(
            """
            INSERT INTO images (page_url, image_url, alt, position, local_path, caption)
            VALUES (?, ?, ?, ?, NULL, NULL)
            """,
            [(parsed.url, img.src, img.alt, img.position) for img in parsed.images],
        )
        conn.commit()


async def parse_pages(
    db_path: str | Path,
    raw_dir: Path = DEFAULT_RAW_DIR,
    limit: int | None = None,
) -> ParseSummary:
    started = time.monotonic()
    summary = ParseSummary()
    rows = await asyncio.to_thread(_get_done_pages_sync, db_path, limit)
    total = len(rows)

    for idx, (url, content_hash) in enumerate(rows, start=1):
        if idx % 100 == 0:
            print(f"parsed {idx}/{total}", flush=True)
        existing_hash = await asyncio.to_thread(_existing_article_hash_sync, db_path, url)
        if content_hash and existing_hash == content_hash:
            summary.skipped += 1
            continue

        url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()
        html_path = raw_dir / f"{url_hash}.html"
        if not html_path.exists():
            summary.empty += 1
            continue

        html = await asyncio.to_thread(html_path.read_text, encoding="utf-8", errors="ignore")
        parsed = parse_html(url, html)
        if parsed.kind == "article" and not parsed.body_markdown.strip():
            summary.empty += 1

        parsed_at = datetime.now(timezone.utc).isoformat()
        await asyncio.to_thread(_upsert_parsed_sync, db_path, parsed, content_hash, parsed_at)
        summary.parsed += 1

    summary.seconds = time.monotonic() - started
    return summary


async def run_cli(limit: int | None) -> ParseSummary:
    settings = get_settings()
    await init_db(settings.db_path)
    summary = await parse_pages(settings.db_path, limit=limit)
    print(
        f"Summary: parsed={summary.parsed} skipped={summary.skipped} "
        f"empty={summary.empty} seconds={summary.seconds:.2f}"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="HTML parser for Task 1 Knowledge Brain")
    parser.add_argument("--limit", type=int, default=None, help="Max pages to parse")
    args = parser.parse_args()
    asyncio.run(run_cli(args.limit))


if __name__ == "__main__":
    main()
