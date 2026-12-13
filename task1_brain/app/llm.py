# Why: centralizes structured LLM calls behind a single call_claude interface with
# Anthropic as default and optional Gemini dev/eval switching, tenacity retries, and SQLite telemetry.

import asyncio
import base64
import os
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from app.config import Settings, get_settings

T = TypeVar("T", bound=BaseModel)


class InvalidLLMOutputError(Exception):
    """Raised when an LLM fails to return valid structured output matching the schema."""


@dataclass
class LLMCallMeta:
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: float
    prompt_version: str


def _is_retryable_error(exc: BaseException) -> bool:
    if isinstance(exc, (InvalidLLMOutputError, TimeoutError, ConnectionError)):
        return True
    if isinstance(
        exc,
        (
            anthropic.RateLimitError,
            anthropic.InternalServerError,
            anthropic.APIConnectionError,
            anthropic.APITimeoutError,
        ),
    ):
        return True
    if isinstance(exc, anthropic.APIStatusError) and exc.status_code >= 500:
        return True
    api_code = getattr(exc, "code", None)
    if isinstance(api_code, int) and (api_code == 429 or api_code >= 500):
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


def _anthropic_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            parts: list[dict[str, Any]] = []
            for part in content:
                if part.get("type") == "image_bytes":
                    parts.append(
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": part.get("mime_type", "image/png"),
                                "data": base64.b64encode(part["data"]).decode("ascii"),
                            },
                        }
                    )
                else:
                    parts.append(part)
            converted.append({"role": msg.get("role", "user"), "content": parts})
        else:
            converted.append(msg)
    return converted


async def _invoke_anthropic(
    task: str,
    model: str,
    system: str,
    messages: list[dict[str, Any]],
    output_model: type[T],
    client: Any | None,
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
    formatted_messages = _anthropic_messages(messages)

    in_tokens = 0
    out_tokens = 0
    async for attempt in AsyncRetrying(
        stop=stop_after_attempt(3),
        wait=wait_exponential_jitter(initial=1.0, max=10.0),
        retry=retry_if_exception(_is_retryable_error),
        reraise=True,
    ):
        with attempt:
            resp = await aclient.messages.create(
                model=model,
                max_tokens=1024,
                system=system,
                messages=formatted_messages,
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

    parts: list[Any] = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            for part in content:
                if part.get("type") == "image_bytes":
                    try:
                        from google.genai import types as gtypes
                        parts.append(gtypes.Part.from_bytes(data=part["data"], mime_type=part.get("mime_type", "image/png")))
                    except ImportError:
                        parts.append({"inline_data": {"data": part["data"], "mime_type": part.get("mime_type", "image/png")}})
                elif part.get("type") == "text":
                    parts.append(part.get("text", ""))
        elif isinstance(content, str):
            parts.append(content)
    contents: Any = parts[0] if len(parts) == 1 and isinstance(parts[0], str) else parts
    in_tokens = 0
    out_tokens = 0

    async for attempt in AsyncRetrying(
        stop=stop_after_attempt(3),
        wait=wait_exponential_jitter(initial=1.0, max=10.0),
        retry=retry_if_exception(_is_retryable_error),
        reraise=True,
    ):
        with attempt:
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
        )
    elif provider == "gemini":
        parsed, in_tokens, out_tokens = await _invoke_gemini(
            model=effective_model,
            system=system,
            messages=messages,
            output_model=output_model,
            client=client,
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
