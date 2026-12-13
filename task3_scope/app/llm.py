# Why: centralizes structured LLM calls for task3_scope with Anthropic default, Gemini dev switch,
# shared 12 RPM throttle, 429 retryDelay handling, tenacity retries, and SQLite telemetry.

import asyncio
import os
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception,
    wait_exponential_jitter,
)

from app.config import Settings, get_settings

T = TypeVar("T", bound=BaseModel)

_throttle_lock = asyncio.Lock()
_last_call_ts: float | None = None
RETRY_DELAY_RE = re.compile(r"retryDelay['\"]?\s*[:=]\s*['\"]?(\d+(?:\.\d+)?)s?", re.IGNORECASE)


def reset_throttle() -> None:
    global _last_call_ts
    _last_call_ts = None


async def acquire_throttle(
    rpm: int,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    global _last_call_ts
    if rpm <= 0:
        return
    min_interval = 60.0 / rpm
    async with _throttle_lock:
        now = clock()
        if _last_call_ts is not None:
            elapsed = now - _last_call_ts
            if elapsed < min_interval:
                await sleeper(min_interval - elapsed)
        _last_call_ts = clock()


class InvalidLLMOutputError(Exception):
    """Raised when an LLM fails to return valid structured output matching the schema."""


@dataclass
class LLMCallMeta:
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: float
    prompt_version: str


def _is_429(exc: BaseException | None) -> bool:
    if exc is None:
        return False
    if isinstance(exc, anthropic.RateLimitError):
        return True
    code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if code == 429:
        return True
    msg = str(exc).lower()
    return "429" in msg or "resource_exhausted" in msg


def _extract_retry_delay(exc: BaseException | None) -> float:
    if exc is not None:
        match = RETRY_DELAY_RE.search(str(exc))
        if match:
            return float(match.group(1)) + 2.0
    return 25.0 + 2.0


def _wait_strategy(retry_state: RetryCallState) -> float:
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    if _is_429(exc):
        return _extract_retry_delay(exc)
    return wait_exponential_jitter(initial=1.0, max=10.0)(retry_state)


def _stop_strategy(retry_state: RetryCallState) -> bool:
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    max_attempts = 5 if _is_429(exc) else 3
    return retry_state.attempt_number >= max_attempts


def _is_retryable_error(exc: BaseException) -> bool:
    if isinstance(exc, (InvalidLLMOutputError, TimeoutError, ConnectionError)):
        return True
    if _is_429(exc):
        return True
    if isinstance(
        exc,
        (
            anthropic.InternalServerError,
            anthropic.APIConnectionError,
            anthropic.APITimeoutError,
        ),
    ):
        return True
    if isinstance(exc, anthropic.APIStatusError) and exc.status_code >= 500:
        return True
    api_code = getattr(exc, "code", None)
    if isinstance(api_code, int) and api_code >= 500:
        return True
    return False


def _compute_cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    model_prices: dict[str, tuple[float, float]],
) -> float:
    in_price, out_price = model_prices.get(model, (3.0, 15.0))
    return round((input_tokens * in_price + output_tokens * out_price) / 1_000_000, 6)


def _log_llm_call_sync(
    db_path: str | Path,
    task: str,
    model: str,
    meta: LLMCallMeta,
) -> None:
    ts = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO llm_calls (
                task, model, input_tokens, output_tokens, cost_usd, latency_ms, prompt_version, ts
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task,
                model,
                meta.input_tokens,
                meta.output_tokens,
                meta.cost_usd,
                meta.latency_ms,
                meta.prompt_version,
                ts,
            ),
        )
        conn.commit()


async def _invoke_anthropic(
    task: str,
    model: str,
    system: str,
    messages: list[dict[str, Any]],
    output_model: type[T],
    client: Any | None,
    rpm: int,
) -> tuple[T, int, int]:
    aclient = client or anthropic.AsyncAnthropic()
    tool_name = "structured_output"
    tools = [
        {
            "name": tool_name,
            "description": f"Return structured output for {task}.",
            "input_schema": output_model.model_json_schema(),
        }
    ]
    tool_choice = {"type": "tool", "name": tool_name}

    in_tokens = 0
    out_tokens = 0
    async for attempt in AsyncRetrying(
        stop=_stop_strategy,
        wait=_wait_strategy,
        retry=retry_if_exception(_is_retryable_error),
        reraise=True,
    ):
        with attempt:
            await acquire_throttle(rpm)
            resp = await aclient.messages.create(
                model=model,
                max_tokens=2048,
                system=system,
                messages=messages,
                tools=tools,
                tool_choice=tool_choice,
            )
            usage = getattr(resp, "usage", None)
            in_tokens += int(getattr(usage, "input_tokens", 0) or 0)
            out_tokens += int(getattr(usage, "output_tokens", 0) or 0)

            tool_input: Any = None
            for block in getattr(resp, "content", []):
                if getattr(block, "type", None) == "tool_use" and getattr(block, "name", None) == tool_name:
                    tool_input = getattr(block, "input", None)
                    break

            if tool_input is None:
                raise InvalidLLMOutputError("Claude response missing structured_output tool_use block")

            try:
                parsed = output_model.model_validate(tool_input)
            except ValidationError as exc:
                raise InvalidLLMOutputError(f"Schema validation failed: {exc}") from exc

            return parsed, in_tokens, out_tokens

    raise RuntimeError("Unreachable Anthropic retry loop")


async def _invoke_gemini(
    model: str,
    system: str,
    messages: list[dict[str, Any]],
    output_model: type[T],
    client: Any | None,
    rpm: int,
) -> tuple[T, int, int]:
    if client is None:
        from google import genai
        gclient = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
    else:
        gclient = client

    try:
        from google.genai import types
        gen_config: Any = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=output_model,
        )
    except ImportError:
        gen_config = {
            "system_instruction": system,
            "response_mime_type": "application/json",
            "response_schema": output_model.model_json_schema(),
        }

    contents = "\n\n".join(str(m.get("content", "")) for m in messages)
    in_tokens = 0
    out_tokens = 0

    async for attempt in AsyncRetrying(
        stop=_stop_strategy,
        wait=_wait_strategy,
        retry=retry_if_exception(_is_retryable_error),
        reraise=True,
    ):
        with attempt:
            await acquire_throttle(rpm)
            resp = await gclient.aio.models.generate_content(
                model=model,
                contents=contents,
                config=gen_config,
            )
            usage = getattr(resp, "usage_metadata", None)
            in_tokens += int(getattr(usage, "prompt_token_count", 0) or 0)
            out_tokens += int(getattr(usage, "candidates_token_count", 0) or 0)

            raw_text = getattr(resp, "text", None) or ""
            if not raw_text.strip():
                raise InvalidLLMOutputError("Gemini response returned empty text")

            try:
                parsed = output_model.model_validate_json(raw_text)
            except ValidationError as exc:
                raise InvalidLLMOutputError(f"Gemini schema validation failed: {exc}") from exc

            return parsed, in_tokens, out_tokens

    raise RuntimeError("Unreachable Gemini retry loop")


def _resolve_model(provider: str, requested_model: str, settings: Settings) -> str:
    if provider == "gemini" and requested_model.startswith("claude"):
        return settings.gemini_model
    return requested_model


async def call_claude(
    task: str,
    model: str,
    system: str,
    messages: list[dict[str, Any]],
    output_model: type[T],
    prompt_version: str,
    db_path: str | Path | None = None,
    client: Any | None = None,
    settings: Settings | None = None,
) -> tuple[T, LLMCallMeta]:
    cfg = settings or get_settings()
    provider = cfg.llm_provider.strip().lower()
    target_db = db_path or cfg.db_path
    effective_model = _resolve_model(provider, model, cfg)

    started = time.monotonic()
    if provider == "anthropic":
        parsed, in_tokens, out_tokens = await _invoke_anthropic(
            task=task,
            model=effective_model,
            system=system,
            messages=messages,
            output_model=output_model,
            client=client,
            rpm=cfg.gemini_rpm,
        )
    elif provider == "gemini":
        parsed, in_tokens, out_tokens = await _invoke_gemini(
            model=effective_model,
            system=system,
            messages=messages,
            output_model=output_model,
            client=client,
            rpm=cfg.gemini_rpm,
        )
    else:
        raise ValueError(f"Unsupported LLM_PROVIDER: {provider}")

    latency_ms = round((time.monotonic() - started) * 1000, 2)
    cost_usd = _compute_cost_usd(effective_model, in_tokens, out_tokens, cfg.model_prices)
    meta = LLMCallMeta(
        input_tokens=in_tokens,
        output_tokens=out_tokens,
        cost_usd=cost_usd,
        latency_ms=latency_ms,
        prompt_version=prompt_version,
    )
    await asyncio.to_thread(_log_llm_call_sync, target_db, task, effective_model, meta)
    return parsed, meta
