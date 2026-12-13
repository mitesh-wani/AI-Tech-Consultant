# Why: lets us test the full /ask pipeline (retrieval + Claude + citations + cost) without a server.

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ask import answer_question
from app.config import get_settings
from app.db import init_db
from app.search import ChromaDefaultEmbedder


async def _run(question: str) -> None:
    settings = get_settings()
    await init_db(settings.db_path)
    embedder = ChromaDefaultEmbedder(name=settings.embedding_model)
    res = await answer_question(question=question, embedder=embedder, settings=settings)

    print(f"Can answer: {res.can_answer} (confidence={res.confidence:.2f})")
    print(f"Answer:\n{res.answer}\n")
    print("Citations:")
    if res.citations:
        for cit in res.citations:
            print(f"  - {cit.title}: {cit.page_url}")
    else:
        print("  (none)")
    if res.expert_task_id is not None:
        print(f"Expert task created: id={res.expert_task_id}")
    print(f"Cost: ${res.cost_usd:.6f} | Latency: {res.latency_ms:.1f} ms | Prompt: {res.prompt_version}")


def main() -> None:
    parser = argparse.ArgumentParser(description="CLI for Task 1 /ask pipeline")
    parser.add_argument("question", help="Question to ask the Knowledge Brain")
    args = parser.parse_args()
    asyncio.run(_run(args.question))


if __name__ == "__main__":
    main()
