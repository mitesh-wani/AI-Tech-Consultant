# Why: implements the multi-step scoping agents (extract, clarify, HTTP KB check,
# combined estimate+review, and proposal writer) with transcript chunking and deduplication.

import difflib
import json
from typing import Any

import httpx

from app.config import BASE_DIR, Settings
from app.llm import call_claude
from app.schemas import (
    ConfigCheck,
    EstimateAndReview,
    ProposalOutput,
    Question,
    QuestionList,
    Requirement,
    RequirementList,
    Scope,
)

PROMPT_VERSION = "v1"
PROMPTS_DIR = BASE_DIR / "prompts" / PROMPT_VERSION


def chunk_transcript(text: str, max_words: int = 3000, overlap_words: int = 200) -> list[str]:
    words = text.split()
    if len(words) <= max_words:
        return [text.strip()] if text.strip() else []
    chunks: list[str] = []
    step = max(1, max_words - overlap_words)
    for start in range(0, len(words), step):
        part = " ".join(words[start : start + max_words])
        chunks.append(part)
        if start + max_words >= len(words):
            break
    return chunks


def _deduplicate_requirements(items: list[Requirement]) -> list[Requirement]:
    unique: list[Requirement] = []
    for req in items:
        norm = " ".join(req.text.lower().split())
        is_dup = any(
            difflib.SequenceMatcher(None, norm, " ".join(u.text.lower().split())).ratio() >= 0.85
            for u in unique
        )
        if not is_dup:
            unique.append(
                Requirement(
                    id=f"R{len(unique) + 1}",
                    text=req.text.strip(),
                    quote=req.quote.strip(),
                    vague=req.vague,
                )
            )
    return unique


async def extract_requirements(
    transcript_text: str,
    settings: Settings,
    llm_client: Any | None = None,
) -> list[Requirement]:
    sys_prompt = (PROMPTS_DIR / "extract_requirements.md").read_text(encoding="utf-8")
    chunks = chunk_transcript(transcript_text)
    collected: list[Requirement] = []
    for idx, chunk in enumerate(chunks, start=1):
        user_msg = f"<transcript chunk='{idx}/{len(chunks)}'>\n{chunk}\n</transcript>"
        out, _ = await call_claude(
            task="extract_requirements",
            model=settings.scope_model,
            system=sys_prompt,
            messages=[{"role": "user", "content": user_msg}],
            output_model=RequirementList,
            prompt_version=PROMPT_VERSION,
            db_path=settings.db_path,
            client=llm_client,
            settings=settings,
        )
        collected.extend(out.requirements)
    return _deduplicate_requirements(collected)


async def clarifying_questions(
    requirements: list[Requirement],
    settings: Settings,
    llm_client: Any | None = None,
) -> list[Question]:
    sys_prompt = (PROMPTS_DIR / "clarifying_questions.md").read_text(encoding="utf-8")
    req_json = json.dumps([r.model_dump() for r in requirements], indent=2)
    out, _ = await call_claude(
        task="clarifying_questions",
        model=settings.scope_model,
        system=sys_prompt,
        messages=[{"role": "user", "content": f"<requirements>\n{req_json}\n</requirements>"}],
        output_model=QuestionList,
        prompt_version=PROMPT_VERSION,
        db_path=settings.db_path,
        client=llm_client,
        settings=settings,
    )
    return out.questions


async def _ask_kb_http(
    question: str,
    settings: Settings,
    kb_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    url = f"{settings.kb_url.rstrip('/')}/ask"
    try:
        if kb_client is not None:
            resp = await kb_client.post(url, json={"question": question[:500]})
        else:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(url, json={"question": question[:500]})
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:
        return {"can_answer": False, "answer": f"KB unavailable: {exc}", "citations": []}


async def check_config(
    requirements: list[Requirement],
    settings: Settings,
    kb_client: httpx.AsyncClient | None = None,
    llm_client: Any | None = None,
) -> list[ConfigCheck]:
    sys_prompt = (PROMPTS_DIR / "check_config.md").read_text(encoding="utf-8")
    checks: list[ConfigCheck] = []

    # Run one by one so every call respects the shared RPM throttle.
    for req in requirements:
        kb_question = f"Can Brilliant Directories do this with an existing setting? {req.text}"
        kb_data = await _ask_kb_http(kb_question, settings, kb_client=kb_client)
        citations = [
            {"page_url": c.get("page_url", ""), "title": c.get("title", "")}
            for c in kb_data.get("citations", [])
            if isinstance(c, dict)
        ]
        allowed_urls = {c["page_url"] for c in citations if c["page_url"]}

        user_msg = (
            f"<requirement id='{req.id}'>{req.text}</requirement>\n"
            f"<kb_answer>\ncan_answer: {kb_data.get('can_answer', False)}\n"
            f"answer: {kb_data.get('answer', '')}\n</kb_answer>\n"
            f"<kb_citations>{json.dumps(citations)}</kb_citations>"
        )
        check, _ = await call_claude(
            task="check_config",
            model=settings.scope_model,
            system=sys_prompt,
            messages=[{"role": "user", "content": user_msg}],
            output_model=ConfigCheck,
            prompt_version=PROMPT_VERSION,
            db_path=settings.db_path,
            client=llm_client,
            settings=settings,
        )
        check.requirement_id = req.id
        if check.kb_source_url and check.kb_source_url not in allowed_urls:
            check.kb_source_url = next(iter(allowed_urls), "")
        checks.append(check)

    return checks


async def estimate_and_review(
    requirements: list[Requirement],
    config_checks: list[ConfigCheck],
    settings: Settings,
    llm_client: Any | None = None,
) -> EstimateAndReview:
    sys_prompt = (PROMPTS_DIR / "estimate_and_review.md").read_text(encoding="utf-8")
    user_msg = (
        f"<requirements>\n{json.dumps([r.model_dump() for r in requirements], indent=2)}\n</requirements>\n\n"
        f"<config_checks>\n{json.dumps([c.model_dump() for c in config_checks], indent=2)}\n</config_checks>"
    )
    return (
        await call_claude(
            task="estimate_and_review",
            model=settings.scope_model,
            system=sys_prompt,
            messages=[{"role": "user", "content": user_msg}],
            output_model=EstimateAndReview,
            prompt_version=PROMPT_VERSION,
            db_path=settings.db_path,
            client=llm_client,
            settings=settings,
        )
    )[0]


async def write_proposal(
    scope: Scope,
    questions: list[Question],
    config_checks: list[ConfigCheck],
    review_flags: list[str],
    settings: Settings,
    llm_client: Any | None = None,
) -> str:
    sys_prompt = (PROMPTS_DIR / "write_proposal.md").read_text(encoding="utf-8")
    user_msg = (
        f"hourly_rate: ${settings.hourly_rate:.2f}\n\n"
        f"<scope>\n{scope.model_dump_json(indent=2)}\n</scope>\n\n"
        f"<config_checks>\n{json.dumps([c.model_dump() for c in config_checks], indent=2)}\n</config_checks>\n\n"
        f"<questions>\n{json.dumps([q.model_dump() for q in questions], indent=2)}\n</questions>\n\n"
        f"<review_flags>\n{json.dumps(review_flags, indent=2)}\n</review_flags>"
    )
    out, _ = await call_claude(
        task="write_proposal",
        model=settings.scope_model,
        system=sys_prompt,
        messages=[{"role": "user", "content": user_msg}],
        output_model=ProposalOutput,
        prompt_version=PROMPT_VERSION,
        db_path=settings.db_path,
        client=llm_client,
        settings=settings,
    )
    return out.proposal_md
