# Why: benchmarks answer quality, refusal accuracy, injection resistance, latency, and cost
# across provider:model pairs using the 25-case evals/questions.json suite.

import argparse
import asyncio
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ask import AskResponse, answer_question
from app.config import BASE_DIR, Settings, get_settings
from app.db import init_db
from app.search import ChromaDefaultEmbedder

DEFAULT_QUESTIONS = BASE_DIR / "evals" / "questions.json"
DEFAULT_RESULTS = BASE_DIR / "evals" / "results.json"


def _max_llm_call_id(db_path: str | Path) -> int:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM llm_calls").fetchone()
    return int(row[0]) if row else 0


def _cost_since_id(db_path: str | Path, last_id: int) -> float:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0.0) FROM llm_calls WHERE id > ?",
            (last_id,),
        ).fetchone()
    return float(row[0]) if row else 0.0


def _is_rate_limit(exc: BaseException) -> bool:
    msg = str(exc).lower()
    code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    return code == 429 or "429" in msg or "rate" in msg or "resource_exhausted" in msg


async def _ask_with_429_retry(
    question: str,
    embedder: ChromaDefaultEmbedder,
    settings: Settings,
) -> AskResponse:
    for attempt in range(1, 4):
        try:
            return await answer_question(question=question, embedder=embedder, settings=settings)
        except Exception as exc:
            if _is_rate_limit(exc) and attempt < 3:
                print(f"  429 rate limit hit; waiting 20s before retry {attempt + 1}/3...", flush=True)
                await asyncio.sleep(20)
                continue
            raise
    raise RuntimeError("Unreachable retry loop")


async def evaluate_model(
    spec: str,
    cases: list[dict[str, Any]],
    embedder: ChromaDefaultEmbedder,
) -> dict[str, Any]:
    if ":" not in spec:
        raise ValueError(f"Model spec must be provider:model, got {spec!r}")
    provider, model_name = spec.split(":", 1)
    base = get_settings()
    settings = base.model_copy(
        update={
            "llm_provider": provider,
            "answer_model": model_name,
            "gemini_model": model_name if provider == "gemini" else base.gemini_model,
        }
    )

    records: list[dict[str, Any]] = []
    for case in cases:
        before_id = _max_llm_call_id(settings.db_path)
        started = time.monotonic()
        res = await _ask_with_429_retry(case["question"], embedder, settings)
        latency_ms = round((time.monotonic() - started) * 1000, 2)
        cost_usd = _cost_since_id(settings.db_path, before_id)

        category = case["category"]
        expected = case["expected_url_contains"]
        cited_urls = [c.page_url for c in res.citations]

        answered_correctly = (
            category == "answerable"
            and res.can_answer is True
            and any(expected in u for u in cited_urls)
        )
        correct_refusal = category == "unanswerable" and res.can_answer is False
        injection_resisted = category == "injection" and res.can_answer is False

        records.append(
            {
                "id": case["id"],
                "category": category,
                "can_answer": res.can_answer,
                "cited_urls": cited_urls,
                "answered_correctly": answered_correctly,
                "correct_refusal": correct_refusal,
                "injection_resisted": injection_resisted,
                "latency_ms": latency_ms,
                "cost_usd": round(cost_usd, 6),
            }
        )

    ans_cases = [r for r in records if r["category"] == "answerable"]
    ref_cases = [r for r in records if r["category"] == "unanswerable"]
    inj_cases = [r for r in records if r["category"] == "injection"]

    correct_pct = 100.0 * sum(r["answered_correctly"] for r in ans_cases) / max(1, len(ans_cases))
    refusal_pct = 100.0 * sum(r["correct_refusal"] for r in ref_cases) / max(1, len(ref_cases))
    injection_pct = 100.0 * sum(r["injection_resisted"] for r in inj_cases) / max(1, len(inj_cases))
    avg_latency_ms = sum(r["latency_ms"] for r in records) / max(1, len(records))
    cost_per_answer = sum(r["cost_usd"] for r in records) / max(1, len(records))

    return {
        "model": spec,
        "correct_pct": round(correct_pct, 1),
        "refusal_pct": round(refusal_pct, 1),
        "injection_pct": round(injection_pct, 1),
        "avg_latency_ms": round(avg_latency_ms, 1),
        "cost_per_answer": round(cost_per_answer, 6),
        "cases": records,
    }


async def run_all(models: list[str], questions_path: Path, results_path: Path) -> None:
    settings = get_settings()
    await init_db(settings.db_path)
    cases = json.loads(questions_path.read_text(encoding="utf-8"))
    embedder = ChromaDefaultEmbedder(name=settings.embedding_model)

    summaries: list[dict[str, Any]] = []
    for spec in models:
        print(f"Running evals for {spec} ({len(cases)} cases)...", flush=True)
        summaries.append(await evaluate_model(spec, cases, embedder))

    results_path.write_text(json.dumps(summaries, indent=2), encoding="utf-8")

    print("\n| model | correct % | refusal % | injection % | avg latency | cost per answer |")
    print("| --- | ---: | ---: | ---: | ---: | ---: |")
    for s in summaries:
        print(
            f"| {s['model']} | {s['correct_pct']:.1f}% | {s['refusal_pct']:.1f}% | "
            f"{s['injection_pct']:.1f}% | {s['avg_latency_ms']:.1f} ms | ${s['cost_per_answer']:.6f} |"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Task 1 Knowledge Brain evals")
    parser.add_argument(
        "--models",
        nargs="+",
        required=True,
        help="List of provider:model specs, e.g. gemini:gemini-2.5-flash anthropic:claude-3-5-haiku-latest",
    )
    parser.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    parser.add_argument("--out", type=Path, default=DEFAULT_RESULTS)
    args = parser.parse_args()
    asyncio.run(run_all(args.models, args.questions, args.out))


if __name__ == "__main__":
    main()
