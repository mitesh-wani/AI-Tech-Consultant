# Why: demonstrates that marking a URL deleted removes it from hybrid_search results immediately.

import asyncio
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings
from app.refresh import mark_url_deleted_sync
from app.search import ChromaDefaultEmbedder, hybrid_search


async def _run_demo() -> None:
    settings = get_settings()
    embedder = ChromaDefaultEmbedder(name=settings.embedding_model)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        demo_db = tmp_dir / "brain.db"
        demo_chroma = tmp_dir / "chroma"
        shutil.copy2(settings.db_path, demo_db)
        shutil.copytree(settings.chroma_dir, demo_chroma)

        query = "how to add a member"
        before = await hybrid_search(query, demo_db, demo_chroma, embedder, k=3)
        print("BEFORE delete:")
        for i, r in enumerate(before, 1):
            print(f"  {i}. {r.title} ({r.page_url}) score={r.score}")

        if before:
            target_url = before[0].page_url
            print(f"\nSimulating removal of: {target_url}")
            mark_url_deleted_sync(demo_db, demo_chroma, target_url)
            status = sqlite3.connect(demo_db).execute(
                "SELECT status FROM pages WHERE url = ?", (target_url,)
            ).fetchone()[0]
            print(f"Updated pages.status = {status!r}")

            after = await hybrid_search(query, demo_db, demo_chroma, embedder, k=3)
            print("\nAFTER delete:")
            for i, r in enumerate(after, 1):
                print(f"  {i}. {r.title} ({r.page_url}) score={r.score}")
            print("Top deleted URL present after delete?", any(r.page_url == target_url for r in after))


if __name__ == "__main__":
    asyncio.run(_run_demo())
