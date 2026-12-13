# Why: evaluates requirement recall, config-detection accuracy, schema-valid rate,
# latency, and cost across 20 synthetic scoping cases (with --fake mode for zero-quota runs).

import argparse
import asyncio
import json
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents import check_config, extract_requirements
from app.config import BASE_DIR, Settings, get_settings
from app.db import init_db

CASES_PATH = BASE_DIR / "evals" / "cases.json"


class StubScopeLLM:
    def __init__(self) -> None:
        self.messages = self

    async def create(self, **kwargs: Any) -> Any:
        desc = kwargs["tools"][0]["description"]
        user_msg = kwargs["messages"][0]["content"]
        if "extract_requirements" in desc:
            lines = [ln.strip() for ln in user_msg.splitlines() if ln.strip().startswith("Client:")]
            text = " ".join(lines) or user_msg[:120]
            payload = {
                "requirements": [
                    {"id": "R1", "text": text, "quote": lines[0] if lines else text[:50], "vague": False}
                ]
            }
        else:
            can_use = "can_answer: True" in user_msg
            payload = {
                "requirement_id": "R1",
                "can_use_existing_setting": can_use,
                "setting_name": "Built-in Setting" if can_use else "none",
                "kb_source_url": "https://support.brilliantdirectories.com/kb/builtin" if can_use else "",
                "note": "Solved by built-in setting." if can_use else "Custom work needed.",
            }
        block = SimpleNamespace(type="tool_use", name="structured_output", input=payload)
        usage = SimpleNamespace(input_tokens=60, output_tokens=20)
        return SimpleNamespace(content=[block], usage=usage)


def _fake_kb_transport() -> httpx.MockTransport:
    builtin_keywords = (
        "csv", "logo", "review", "calendar", "event", "newsletter", "email",
        "maps", "backup", "localize", "text label", "www", "stripe", "coupon",
        "service area", "seo", "static",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        q = request.content.decode("utf-8").lower()
        is_builtin = any(kw in q for kw in builtin_keywords)
        if is_builtin:
            return httpx.Response(
                200,
                json={
                    "can_answer": True,
                    "answer": "Brilliant Directories supports this via a built-in setting.",
                    "citations": [{"page_url": "https://support.brilliantdirectories.com/kb/builtin", "title": "KB Guide"}],
                },
            )
        return httpx.Response(200, json={"can_answer": False, "answer": "No built-in setting.", "citations": []})

    return httpx.MockTransport(handler)


async def evaluate_spec(spec: str, cases: list[dict[str, Any]], use_fake: bool) -> dict[str, Any]:
    if ":" not in spec:
        raise ValueError(f"Expected provider:model, got {spec!r}")
    provider, model_name = spec.split(":", 1)
    base = get_settings()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db_file = Path(tmp) / "eval_scope.db"
        await init_db(db_file)
        settings = base.model_copy(
            update={
                "llm_provider": "anthropic" if use_fake else provider,
                "scope_model": model_name,
                "gemini_model": model_name if provider == "gemini" else base.gemini_model,
                "gemini_rpm": 0 if use_fake else base.gemini_rpm,
                "db_path": str(db_file),
            }
        )
        llm_client = StubScopeLLM() if use_fake else None
        kb_client = httpx.AsyncClient(transport=_fake_kb_transport()) if use_fake else None

        recalls: list[float] = []
        config_hits = 0
        schema_valid = 0
        latencies: list[float] = []

        try:
            for case in cases:
                started = time.monotonic()
                try:
                    reqs = await extract_requirements(case["transcript"], settings, llm_client=llm_client)
                    checks = await check_config(reqs, settings, kb_client=kb_client, llm_client=llm_client)
                    schema_valid += 1

                    combined_req_text = " ".join(r.text.lower() for r in reqs)
                    expected = case["expected_requirements"]
                    found = sum(1 for kw in expected if kw.lower() in combined_req_text)
                    recalls.append(found / max(1, len(expected)))

                    predicted_builtin = any(c.can_use_existing_setting for c in checks)
                    if predicted_builtin == bool(case["expected_existing_setting"]):
                        config_hits += 1
                except Exception:
                    recalls.append(0.0)
                latencies.append((time.monotonic() - started) * 1000)
        finally:
            if kb_client is not None:
                await kb_client.aclose()

        with sqlite3.connect(db_file) as conn:
            total_cost = conn.execute("SELECT COALESCE(SUM(cost_usd), 0.0) FROM llm_calls").fetchone()[0]

    n = max(1, len(cases))
    return {
        "model": f"{spec}{'-fake' if use_fake else ''}",
        "req_recall_pct": round(100.0 * sum(recalls) / n, 1),
        "config_acc_pct": round(100.0 * config_hits / n, 1),
        "schema_valid_pct": round(100.0 * schema_valid / n, 1),
        "avg_latency_ms": round(sum(latencies) / n, 1),
        "cost_per_run": round(float(total_cost) / n, 6),
    }


async def run_all(models: list[str], use_fake: bool) -> None:
    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    rows = [await evaluate_spec(spec, cases, use_fake=use_fake) for spec in models]

    print("\n| model | req recall % | config acc % | schema valid % | avg latency | cost per run |")
    print("| --- | ---: | ---: | ---: | ---: | ---: |")
    for r in rows:
        print(
            f"| {r['model']} | {r['req_recall_pct']:.1f}% | {r['config_acc_pct']:.1f}% | "
            f"{r['schema_valid_pct']:.1f}% | {r['avg_latency_ms']:.1f} ms | ${r['cost_per_run']:.6f} |"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Task 3 scoping evals")
    parser.add_argument("--models", nargs="+", default=["gemini:gemini-3.5-flash-lite"])
    parser.add_argument("--fake", action="store_true", help="Use stub model and fake KB with zero quota")
    args = parser.parse_args()
    asyncio.run(run_all(args.models, use_fake=args.fake))


if __name__ == "__main__":
    main()
