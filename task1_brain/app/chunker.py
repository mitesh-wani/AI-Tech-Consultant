# Why: splits articles along heading boundaries without breaking lists or code blocks,
# and prefixes each chunk with Title > Breadcrumb so every chunk is self-contained.

import re
from pydantic import BaseModel

CHUNKER_VERSION = "v1"
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")
LIST_LINE_RE = re.compile(r"^\s*(?:[-*]|\d+\.)\s+")


class Chunk(BaseModel):
    page_url: str
    heading: str
    text: str
    position: int


def estimate_tokens(text: str) -> float:
    return len(text.split()) * 1.3


def _build_prefix(title: str, breadcrumb: list[str]) -> str:
    clean_title = title.strip()
    if breadcrumb:
        return f"{clean_title} > {' > '.join(breadcrumb)}"
    return clean_title


def _split_atomic_blocks(body_markdown: str) -> list[tuple[str, str]]:
    """Return list of (block_type, block_text) where block_type is 'heading' or 'body'."""
    blocks: list[tuple[str, str]] = []
    lines = body_markdown.splitlines()
    i = 0

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        if stripped.startswith("```"):
            buf = [line]
            i += 1
            while i < len(lines):
                buf.append(lines[i])
                if lines[i].strip().startswith("```"):
                    i += 1
                    break
                i += 1
            blocks.append(("body", "\n".join(buf)))
            continue

        if HEADING_RE.match(stripped):
            blocks.append(("heading", stripped))
            i += 1
            continue

        if LIST_LINE_RE.match(line):
            buf = [line]
            i += 1
            while i < len(lines) and (LIST_LINE_RE.match(lines[i]) or (lines[i].startswith("  ") and lines[i].strip())):
                buf.append(lines[i])
                i += 1
            blocks.append(("body", "\n".join(buf)))
            continue

        buf = [line]
        i += 1
        while i < len(lines):
            nxt = lines[i].strip()
            if not nxt or nxt.startswith("```") or HEADING_RE.match(nxt) or LIST_LINE_RE.match(lines[i]):
                break
            buf.append(lines[i])
            i += 1
        blocks.append(("body", "\n".join(buf)))

    return blocks


def chunk_article(
    page_url: str,
    title: str,
    breadcrumb: list[str],
    body_markdown: str,
    min_tokens: int = 300,
    max_tokens: int = 500,
) -> list[Chunk]:
    body = body_markdown.strip()
    if not body:
        return []

    prefix = _build_prefix(title, breadcrumb)
    if estimate_tokens(f"{prefix}\n\n{body}") <= max_tokens:
        first_heading = title.strip()
        for btype, btext in _split_atomic_blocks(body):
            if btype == "heading":
                first_heading = HEADING_RE.match(btext).group(2).strip()  # type: ignore[union-attr]
                break
        return [
            Chunk(
                page_url=page_url,
                heading=first_heading,
                text=f"{prefix}\n\n{body}",
                position=0,
            )
        ]

    sections: list[tuple[str, list[str]]] = []
    current_heading = title.strip()
    current_blocks: list[str] = []

    for btype, btext in _split_atomic_blocks(body):
        if btype == "heading":
            if current_blocks:
                sections.append((current_heading, current_blocks))
                current_blocks = []
            current_heading = HEADING_RE.match(btext).group(2).strip()  # type: ignore[union-attr]
            current_blocks.append(btext)
        else:
            current_blocks.append(btext)

    if current_blocks:
        sections.append((current_heading, current_blocks))

    chunks: list[Chunk] = []
    for sec_heading, sec_blocks in sections:
        buf: list[str] = []
        for block in sec_blocks:
            candidate = "\n\n".join([prefix, *buf, block]) if buf else f"{prefix}\n\n{block}"
            if buf and estimate_tokens(candidate) > max_tokens:
                chunks.append(
                    Chunk(
                        page_url=page_url,
                        heading=sec_heading,
                        text="\n\n".join([prefix, *buf]),
                        position=len(chunks),
                    )
                )
                buf = [block]
            else:
                buf.append(block)
                if estimate_tokens("\n\n".join([prefix, *buf])) >= min_tokens:
                    # Wait for next block check; flush only if next block would exceed max_tokens.
                    continue

        if buf:
            chunks.append(
                Chunk(
                    page_url=page_url,
                    heading=sec_heading,
                    text="\n\n".join([prefix, *buf]),
                    position=len(chunks),
                )
            )

    return chunks
