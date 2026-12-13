# Why: orchestrates email classification, HTTP-only Task 1 KB lookup, grounded reply drafting,
# mandatory safety escalations, and SQLite persistence.

import argparse
import asyncio
import json
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app.autosend import is_autosend_eligible, is_autosend_enabled_sync
from app.config import BASE_DIR, Settings, get_settings
from app.db import init_db
from app.learn import get_recent_examples_sync, get_top_rules_sync
from app.llm import call_claude
from app.schemas import Classification, Draft, EmailInput, ProcessedEmail

PROMPT_VERSION = "v1"
CLASSIFY_PROMPT = BASE_DIR / "prompts" / PROMPT_VERSION / "classify.md"
DRAFT_PROMPT = BASE_DIR / "prompts" / PROMPT_VERSION / "draft.md"
EMAILS_FILE = BASE_DIR / "data" / "emails.json"

LEGAL_THREAT_RE = re.compile(
    r"\b(lawyer|attorney|lawsuit|sue|suing|legal action|court|subpoena)\b",
    re.IGNORECASE,
)


def _format_email_block(email: EmailInput) -> str:
    return (
        "<email>\n"
        f"from: {email.from_addr}\n"
        f"subject: {email.subject}\n"
        f"body:\n{email.body}\n"
        "</email>"
    )


def _has_legal_threat(email: EmailInput) -> bool:
    return bool(LEGAL_THREAT_RE.search(f"{email.subject}\n{email.body}"))


async def _query_kb(
    question: str,
    settings: Settings,
    kb_client: httpx.AsyncClient | None = None,
) -> tuple[dict[str, Any], list[str]]:
    url = f"{settings.kb_url.rstrip('/')}/ask"
    try:
        if kb_client is not None:
            resp = await kb_client.post(url, json={"question": question[:500]})
        else:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(url, json={"question": question[:500]})
        resp.raise_for_status()
        data = resp.json()
        sources = [
            c["page_url"]
            for c in data.get("citations", [])
            if isinstance(c, dict) and c.get("page_url")
        ]
        return data, sources
    except Exception as exc:
        return {"can_answer": False, "answer": f"KB unavailable: {exc}", "citations": []}, []


def _save_to_db_sync(
    db_path: str | Path,
    email: EmailInput,
    classification: Classification,
    draft: Draft,
    rules_version: int,
    status: str,
    latency_ms: float,
    cost_usd: float,
) -> int:
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO emails (
                id, sender, subject, body, true_category, category, intent,
                urgency, sentiment, needs_kb, risk, injection_suspected, processed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                category = excluded.category,
                intent = excluded.intent,
                urgency = excluded.urgency,
                sentiment = excluded.sentiment,
                needs_kb = excluded.needs_kb,
                risk = excluded.risk,
                injection_suspected = excluded.injection_suspected,
                processed_at = excluded.processed_at
            """,
            (
                email.id,
                email.from_addr,
                email.subject,
                email.body,
                email.true_category,
                classification.category,
                classification.intent,
                classification.urgency,
                classification.sentiment,
                int(classification.needs_kb),
                classification.risk,
                int(classification.injection_suspected),
                now,
            ),
        )
        cur = conn.execute(
            """
            INSERT INTO drafts (
                email_id, subject, body, kb_sources, confidence, escalate,
                prompt_version, rules_version, status, latency_ms, cost_usd, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                email.id,
                draft.subject,
                draft.body,
                json.dumps(draft.kb_sources),
                draft.confidence,
                int(draft.escalate),
                PROMPT_VERSION,
                rules_version,
                status,
                latency_ms,
                cost_usd,
                now,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)  # type: ignore[arg-type]


async def process_email(
    email: EmailInput,
    settings: Settings | None = None,
    kb_client: httpx.AsyncClient | None = None,
    llm_client: Any | None = None,
) -> ProcessedEmail:
    cfg = settings or get_settings()
    started = time.monotonic()
    email_block = _format_email_block(email)

    classify_sys = CLASSIFY_PROMPT.read_text(encoding="utf-8")
    classification, c_meta = await call_claude(
        task="classify",
        model=cfg.classify_model,
        system=classify_sys,
        messages=[{"role": "user", "content": email_block}],
        output_model=Classification,
        prompt_version=PROMPT_VERSION,
        db_path=cfg.db_path,
        client=llm_client,
        settings=cfg,
    )

    kb_data: dict[str, Any] = {"can_answer": False, "answer": "", "citations": []}
    allowed_sources: list[str] = []
    if classification.needs_kb and not classification.injection_suspected:
        kb_query = f"{email.subject}\n{email.body}"
        kb_data, allowed_sources = await _query_kb(kb_query, cfg, kb_client=kb_client)

    kind_key = f"{classification.category}/{classification.intent}"
    top_rules, rules_version = await asyncio.to_thread(get_top_rules_sync, cfg.db_path, kind_key, 5)
    examples = await asyncio.to_thread(get_recent_examples_sync, cfg.db_path, kind_key, 2)

    rules_block = "\n".join(f"- {r}" for r in top_rules) if top_rules else "(none)"
    examples_block = (
        "\n---\n".join(f"Subject: {subj}\n{body}" for subj, body in examples)
        if examples
        else "(none)"
    )

    kb_block = (
        "<kb_answer>\n"
        f"can_answer: {kb_data.get('can_answer', False)}\n"
        f"answer: {kb_data.get('answer', '')}\n"
        f"sources: {json.dumps(allowed_sources)}\n"
        "</kb_answer>"
    )
    draft_sys = DRAFT_PROMPT.read_text(encoding="utf-8")
    draft_user = (
        f"{email_block}\n\n"
        f"<classification>\n{classification.model_dump_json()}\n</classification>\n\n"
        f"{kb_block}\n\n"
        f"<learned_rules>\n{rules_block}\n</learned_rules>\n\n"
        f"<examples>\n{examples_block}\n</examples>"
    )

    draft, d_meta = await call_claude(
        task="draft",
        model=cfg.draft_model,
        system=draft_sys,
        messages=[{"role": "user", "content": draft_user}],
        output_model=Draft,
        prompt_version=PROMPT_VERSION,
        db_path=cfg.db_path,
        client=llm_client,
        settings=cfg,
    )

    # Enforce mandatory safety escalations and verified KB citations.
    must_escalate = (
        classification.injection_suspected
        or classification.category in {"refund", "complaint"}
        or _has_legal_threat(email)
    )
    if must_escalate:
        draft.escalate = True
    draft.kb_sources = [u for u in draft.kb_sources if u in allowed_sources]

    auto_on = await asyncio.to_thread(is_autosend_enabled_sync, cfg.db_path, kind_key)
    eligible = is_autosend_eligible(
        classification.category,
        classification.risk,
        draft.escalate,
        classification.injection_suspected,
    )
    draft_status = "auto_sent" if (auto_on and eligible) else "pending"

    total_latency_ms = round((time.monotonic() - started) * 1000, 2)
    total_cost_usd = round(c_meta.cost_usd + d_meta.cost_usd, 6)

    draft_id = await asyncio.to_thread(
        _save_to_db_sync,
        cfg.db_path,
        email,
        classification,
        draft,
        rules_version,
        draft_status,
        total_latency_ms,
        total_cost_usd,
    )
    return ProcessedEmail(
        email_id=email.id,
        draft_id=draft_id,
        classification=classification,
        draft=draft,
        rules_version=rules_version,
        status=draft_status,
        latency_ms=total_latency_ms,
        cost_usd=total_cost_usd,
    )


def _saved_email_ids_sync(db_path: str | Path) -> set[str]:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT DISTINCT email_id FROM drafts").fetchall()
    return {str(r[0]) for r in rows}


async def run_batch(limit: int | None) -> None:
    settings = get_settings()
    await init_db(settings.db_path)
    raw = json.loads(EMAILS_FILE.read_text(encoding="utf-8"))
    if limit is not None:
        raw = raw[:limit]

    saved_ids = await asyncio.to_thread(_saved_email_ids_sync, settings.db_path)
    emails = [EmailInput.model_validate(item) for item in raw if item["id"] not in saved_ids]
    skipped = len(raw) - len(emails)
    if skipped:
        print(f"Resuming: skipped {skipped} already-drafted emails.", flush=True)

    correct = 0
    labeled = 0
    total_latency = 0.0
    total_cost = 0.0

    for idx, email in enumerate(emails, start=1):
        res = await process_email(email, settings=settings)
        total_latency += res.latency_ms
        total_cost += res.cost_usd
        if email.true_category:
            labeled += 1
            if res.classification.category == email.true_category:
                correct += 1
        if idx % 5 == 0:
            print(f"processed {idx}/{len(emails)}", flush=True)

    acc = (100.0 * correct / labeled) if labeled else 0.0
    avg_lat = total_latency / max(1, len(emails))
    avg_cost = total_cost / max(1, len(emails))
    print(
        f"Summary: processed={len(emails)} accuracy={acc:.1f}% ({correct}/{labeled}) "
        f"avg_latency={avg_lat:.1f}ms avg_cost=${avg_cost:.6f}"
    )


def show_errors(db_path: str | Path) -> None:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT e.id, e.subject, e.true_category, e.category, e.injection_suspected,
                   COALESCE(d.escalate, 0)
            FROM emails e
            LEFT JOIN drafts d ON d.id = (
                SELECT MAX(id) FROM drafts WHERE email_id = e.id
            )
            WHERE e.true_category IS NOT NULL
            ORDER BY e.id
            """
        ).fetchall()

    if not rows:
        print("No labeled emails found in SQLite.")
        return

    mismatches = [r for r in rows if r[2] != r[3]]
    print(f"Misclassified: {len(mismatches)}/{len(rows)}")
    for eid, subj, true_cat, pred_cat, inj, esc in mismatches:
        print(
            f"  {eid}: true={true_cat} pred={pred_cat} "
            f"injection={bool(inj)} escalate={bool(esc)} | {subj}"
        )

    confusion: dict[str, dict[str, int]] = {}
    for _, _, true_cat, pred_cat, _, _ in rows:
        bucket = confusion.setdefault(true_cat, {})
        bucket[pred_cat] = bucket.get(pred_cat, 0) + 1

    print("\nConfusion by true_category:")
    for true_cat in sorted(confusion):
        counts = ", ".join(f"{pred}:{cnt}" for pred, cnt in sorted(confusion[true_cat].items()))
        print(f"  {true_cat:12s} -> {counts}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Process customer inbox emails for Task 2")
    parser.add_argument("--limit", type=int, default=None, help="Max emails to process")
    parser.add_argument("--show-errors", action="store_true", help="Print misclassified emails and confusion table from SQLite")
    args = parser.parse_args()
    if args.show_errors:
        show_errors(get_settings().db_path)
    else:
        asyncio.run(run_batch(args.limit))


if __name__ == "__main__":
    main()
