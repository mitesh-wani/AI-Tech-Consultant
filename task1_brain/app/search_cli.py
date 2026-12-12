# Why: lets us test hybrid_search from the command line without starting the HTTP server.

import argparse
import asyncio

from app.config import get_settings
from app.db import init_db
from app.search import ChromaDefaultEmbedder, hybrid_search


async def run_search(query: str, k: int = 5) -> None:
    settings = get_settings()
    await init_db(settings.db_path)
    embedder = ChromaDefaultEmbedder(name=settings.embedding_model)
    results = await hybrid_search(
        query=query,
        db_path=settings.db_path,
        chroma_dir=settings.chroma_dir,
        embedder=embedder,
        k=k,
    )
    if not results:
        print("No results found.")
        return
    for idx, res in enumerate(results, start=1):
        crumb = " > ".join(res.breadcrumb)
        snippet = " ".join(res.text.split())[:150]
        print(f"{idx}. {res.title} [{crumb}] (score={res.score:.4f})")
        print(f"   {snippet}")


def main() -> None:
    parser = argparse.ArgumentParser(description="CLI for Task 1 hybrid search")
    parser.add_argument("query", help="Search query")
    args = parser.parse_args()
    asyncio.run(run_search(args.query, k=5))


if __name__ == "__main__":
    main()
