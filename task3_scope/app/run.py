# Why: orchestrates the full scoping pipeline from transcript files to a saved draft Scope
# and proposal.md, printing a summary table from the CLI.

import argparse
import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app.agents import (
    PROMPT_VERSION,
    check_config,
    clarifying_questions,
    estimate_and_review,
    extract_requirements,
    write_proposal,
)
from app.config import BASE_DIR, Settings, get_settings
from app.db import init_db
from app.schemas import ConfigCheck, Question, Scope, ScopeResult


def _next_scope_version_sync(db_path: str | Path) -> int:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM scopes").fetchone()
    return int(row[0]) + 1


def _save_scope_sync(
    db_path: str | Path,
    scope: Scope,
    proposal_md: str,
    questions: list[Question],
    config_checks: list[ConfigCheck],
    review_flags: list[str],
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    result_blob = json.dumps(
        {
            "questions": [q.model_dump() for q in questions],
            "config_checks": [c.model_dump() for c in config_checks],
            "review_flags": review_flags,
        }
    )
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO scopes (version, status, scope_json, proposal_md, result_json, prompt_version, created_at)
            VALUES (?, 'draft', ?, ?, ?, ?, ?)
            """,
            (scope.version, scope.model_dump_json(), proposal_md, result_blob, PROMPT_VERSION, now),
        )
        conn.commit()


async def run_scope(
    files: list[str | Path],
    settings: Settings | None = None,
    kb_client: httpx.AsyncClient | None = None,
    llm_client: Any | None = None,
) -> ScopeResult:
    cfg = settings or get_settings()
    await init_db(cfg.db_path)

    parts: list[str] = []
    for f in files:
        p = Path(f)
        if not p.is_absolute():
            p = BASE_DIR / p
        parts.append(f"=== {p.name} ===\n{p.read_text(encoding='utf-8')}")
    combined_transcript = "\n\n".join(parts)

    requirements = await extract_requirements(combined_transcript, cfg, llm_client=llm_client)
    questions = await clarifying_questions(requirements, cfg, llm_client=llm_client)
    config_checks = await check_config(requirements, cfg, kb_client=kb_client, llm_client=llm_client)
    est_rev = await estimate_and_review(requirements, config_checks, cfg, llm_client=llm_client)

    total_low = round(sum(t.hours_low for t in est_rev.tasks), 2)
    total_high = round(sum(t.hours_high for t in est_rev.tasks), 2)
    version = await asyncio.to_thread(_next_scope_version_sync, cfg.db_path)

    scope = Scope(
        version=version,
        requirements=requirements,
        tasks=est_rev.tasks,
        total_hours_low=total_low,
        total_hours_high=total_high,
        status="draft",
    )
    proposal_md = await write_proposal(
        scope=scope,
        questions=questions,
        config_checks=config_checks,
        review_flags=est_rev.review_flags,
        settings=cfg,
        llm_client=llm_client,
    )
    await asyncio.to_thread(
        _save_scope_sync,
        cfg.db_path,
        scope,
        proposal_md,
        questions,
        config_checks,
        est_rev.review_flags,
    )

    return ScopeResult(
        scope=scope,
        questions=questions,
        config_checks=config_checks,
        review_flags=est_rev.review_flags,
        proposal_md=proposal_md,
    )


def _print_summary(result: ScopeResult) -> None:
    check_by_req = {c.requirement_id: c for c in result.config_checks}
    tasks_by_req: dict[str, list[tuple[float, float]]] = {}
    for t in result.scope.tasks:
        tasks_by_req.setdefault(t.requirement_id, []).append((t.hours_low, t.hours_high))

    print(f"\nScope v{result.scope.version} (status={result.scope.status})")
    print("| Req | Existing Setting? | Source | Hours | Requirement |")
    print("| --- | --- | --- | --- | --- |")
    for r in result.scope.requirements:
        chk = check_by_req.get(r.id)
        existing = "Yes" if (chk and chk.can_use_existing_setting) else "No"
        src = chk.kb_source_url if (chk and chk.kb_source_url) else "-"
        hrs = tasks_by_req.get(r.id, [])
        low = sum(h[0] for h in hrs)
        high = sum(h[1] for h in hrs)
        print(f"| {r.id} | {existing} | {src} | {low:.1f}-{high:.1f}h | {r.text[:60]} |")
    print(f"\nTotal hours: {result.scope.total_hours_low:.1f}-{result.scope.total_hours_high:.1f}h")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Task 3 scoping pipeline")
    parser.add_argument("--files", nargs="+", required=True, help="Transcript file paths")
    parser.add_argument("--out", default="proposal.md", help="Output proposal markdown path")
    args = parser.parse_args()

    result = asyncio.run(run_scope(args.files))
    _print_summary(result)
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = BASE_DIR / out_path
    out_path.write_text(result.proposal_md, encoding="utf-8")
    print(f"Saved proposal to {out_path}")


if __name__ == "__main__":
    main()
