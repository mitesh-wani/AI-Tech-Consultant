# Why: diffs an approved Scope v1 against a follow-up transcript, reusing unchanged v1 tasks,
# re-estimating only changed/new items, and flagging >20% scope creep.

import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

from app.agents import PROMPT_VERSION, PROMPTS_DIR, check_config, estimate_and_review, write_proposal
from app.config import Settings, get_settings
from app.llm import call_claude
from app.schemas import ConfigCheck, Requirement, Scope, Task


class DiffChangedReq(BaseModel):
    requirement_id: str
    old_text: str
    new_text: str
    quote: str = ""
    vague: bool = False


class DiffOutOfScopeAsk(BaseModel):
    text: str
    quote: str = ""
    reason: str


class DiffPlan(BaseModel):
    unchanged_ids: list[str] = Field(default_factory=list)
    changed: list[DiffChangedReq] = Field(default_factory=list)
    removed_ids: list[str] = Field(default_factory=list)
    new_requirements: list[Requirement] = Field(default_factory=list)
    out_of_scope_asks: list[DiffOutOfScopeAsk] = Field(default_factory=list)


class ChangedItem(BaseModel):
    requirement_id: str
    old_text: str
    new_text: str
    hours_delta_low: float
    hours_delta_high: float


class OutOfScopeItem(BaseModel):
    title: str
    hours_low: float
    hours_high: float
    reason: str


class ChangeReport(BaseModel):
    from_version: int
    to_version: int
    unchanged: list[str]
    changed: list[ChangedItem]
    new: list[Requirement]
    removed: list[Requirement]
    out_of_scope_extra_quote: list[OutOfScopeItem]
    extra_hours_pct: float
    quote_separately_alert: bool


def _save_diff_sync(
    db_path: str | Path,
    scope_v2: Scope,
    proposal_md: str,
    report: ChangeReport,
    config_checks: list[ConfigCheck],
    review_flags: list[str],
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    result_blob = json.dumps(
        {
            "config_checks": [c.model_dump() for c in config_checks],
            "questions": [],
            "review_flags": review_flags,
        }
    )
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO scopes (version, status, scope_json, proposal_md, result_json, prompt_version, created_at)
            VALUES (?, 'draft', ?, ?, ?, ?, ?)
            """,
            (scope_v2.version, scope_v2.model_dump_json(), proposal_md, result_blob, PROMPT_VERSION, now),
        )
        conn.execute(
            """
            INSERT INTO change_reports (from_version, to_version, report_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (report.from_version, report.to_version, report.model_dump_json(), now),
        )
        conn.commit()


async def diff_scope(
    v1: Scope,
    new_transcript: str,
    settings: Settings | None = None,
    kb_client: httpx.AsyncClient | None = None,
    llm_client: Any | None = None,
) -> tuple[Scope, ChangeReport, str]:
    cfg = settings or get_settings()
    sys_prompt = (PROMPTS_DIR / "diff_scope.md").read_text(encoding="utf-8")
    user_msg = (
        f"<approved_scope_v1>\n{v1.model_dump_json(indent=2)}\n</approved_scope_v1>\n\n"
        f"<new_transcript>\n{new_transcript}\n</new_transcript>"
    )
    plan, _ = await call_claude(
        task="diff_scope",
        model=cfg.scope_model,
        system=sys_prompt,
        messages=[{"role": "user", "content": user_msg}],
        output_model=DiffPlan,
        prompt_version=PROMPT_VERSION,
        db_path=cfg.db_path,
        client=llm_client,
        settings=cfg,
    )

    v1_reqs = {r.id: r for r in v1.requirements}
    v1_tasks_by_req: dict[str, list[Task]] = {}
    for t in v1.tasks:
        v1_tasks_by_req.setdefault(t.requirement_id, []).append(t)

    # Reuse unchanged v1 requirements and tasks without re-estimating.
    reused_reqs: list[Requirement] = [v1_reqs[rid] for rid in plan.unchanged_ids if rid in v1_reqs]
    reused_tasks: list[Task] = []
    for rid in plan.unchanged_ids:
        reused_tasks.extend(v1_tasks_by_req.get(rid, []))

    removed_reqs = [v1_reqs[rid] for rid in plan.removed_ids if rid in v1_reqs]

    changed_reqs = [
        Requirement(id=c.requirement_id, text=c.new_text, quote=c.quote, vague=c.vague)
        for c in plan.changed
    ]
    new_reqs = [
        Requirement(
            id=r.id or f"R_NEW_{idx}",
            text=r.text,
            quote=r.quote,
            vague=r.vague,
        )
        for idx, r in enumerate(plan.new_requirements, start=1)
    ]

    delta_reqs = changed_reqs + new_reqs
    oos_reqs = [
        Requirement(id=f"OOS{idx}", text=o.text, quote=o.quote, vague=False)
        for idx, o in enumerate(plan.out_of_scope_asks, start=1)
    ]

    checks: list[ConfigCheck] = []
    new_tasks: list[Task] = []
    review_flags: list[str] = []
    if delta_reqs or oos_reqs:
        checks = await check_config(delta_reqs + oos_reqs, cfg, kb_client=kb_client, llm_client=llm_client)
        est_rev = await estimate_and_review(delta_reqs + oos_reqs, checks, cfg, llm_client=llm_client)
        new_tasks = est_rev.tasks
        review_flags = est_rev.review_flags

    tasks_by_req: dict[str, list[Task]] = {}
    for t in new_tasks:
        tasks_by_req.setdefault(t.requirement_id, []).append(t)

    changed_items: list[ChangedItem] = []
    for c in plan.changed:
        old_low = sum(t.hours_low for t in v1_tasks_by_req.get(c.requirement_id, []))
        old_high = sum(t.hours_high for t in v1_tasks_by_req.get(c.requirement_id, []))
        cur_low = sum(t.hours_low for t in tasks_by_req.get(c.requirement_id, []))
        cur_high = sum(t.hours_high for t in tasks_by_req.get(c.requirement_id, []))
        changed_items.append(
            ChangedItem(
                requirement_id=c.requirement_id,
                old_text=c.old_text,
                new_text=c.new_text,
                hours_delta_low=round(cur_low - old_low, 2),
                hours_delta_high=round(cur_high - old_high, 2),
            )
        )

    oos_items: list[OutOfScopeItem] = []
    for idx, o in enumerate(plan.out_of_scope_asks, start=1):
        oid = f"OOS{idx}"
        o_tasks = tasks_by_req.get(oid, [])
        o_low = sum(t.hours_low for t in o_tasks) or 8.0
        o_high = sum(t.hours_high for t in o_tasks) or 16.0
        oos_items.append(
            OutOfScopeItem(
                title=o.text,
                hours_low=round(o_low, 2),
                hours_high=round(o_high, 2),
                reason=o.reason,
            )
        )

    in_scope_delta_tasks = [t for t in new_tasks if not t.requirement_id.startswith("OOS")]
    all_v2_reqs = reused_reqs + delta_reqs
    all_v2_tasks = reused_tasks + in_scope_delta_tasks

    v2_low = round(sum(t.hours_low for t in all_v2_tasks), 2)
    v2_high = round(sum(t.hours_high for t in all_v2_tasks), 2)
    extra_hours = max(0.0, v2_high - v1.total_hours_high) + sum(o.hours_high for o in oos_items)
    extra_pct = round(100.0 * extra_hours / max(1.0, v1.total_hours_high), 1)
    quote_alert = extra_pct > 20.0

    scope_v2 = Scope(
        version=v1.version + 1,
        requirements=all_v2_reqs,
        tasks=all_v2_tasks,
        total_hours_low=v2_low,
        total_hours_high=v2_high,
        status="draft",
    )
    report = ChangeReport(
        from_version=v1.version,
        to_version=scope_v2.version,
        unchanged=[f"{r.id}: {r.text}" for r in reused_reqs],
        changed=changed_items,
        new=new_reqs,
        removed=removed_reqs,
        out_of_scope_extra_quote=oos_items,
        extra_hours_pct=extra_pct,
        quote_separately_alert=quote_alert,
    )

    proposal_md = await write_proposal(
        scope=scope_v2,
        questions=[],
        config_checks=checks,
        review_flags=review_flags,
        settings=cfg,
        llm_client=llm_client,
    )
    await asyncio.to_thread(_save_diff_sync, cfg.db_path, scope_v2, proposal_md, report, checks, review_flags)
    return scope_v2, report, proposal_md
