"""The model server (vLLM on Modal, or a local llama-server), through the official openai SDK."""

import asyncio
from dataclasses import dataclass
from functools import cache
from typing import Any

from openai import AsyncOpenAI, Timeout

from repody_idp.settings import get_settings


@dataclass(frozen=True, slots=True)
class Reply:
    text: str
    truncated: bool  # the model stopped at its token limit: the answer is incomplete


@cache
def _client() -> AsyncOpenAI:
    """One client (connection pool), reused across requests."""
    settings = get_settings()
    return AsyncOpenAI(
        base_url=settings.inference_base_url,
        api_key=settings.inference_api_key.get_secret_value() or "unused",
        timeout=Timeout(settings.inference_timeout_seconds, connect=10.0, write=30.0),
        max_retries=0,
    )


@cache
def _slots() -> asyncio.Semaphore:
    """The requests this process has in flight to the server."""
    return asyncio.Semaphore(get_settings().inference_concurrency)


def slot() -> asyncio.Semaphore:
    """Hold it (``async with``) from rendering a request's pages to its answer."""
    return _slots()


async def chat(request: dict[str, Any]) -> Reply:
    """The first choice of ``chat.completions.create(**request)`` from the NuExtract server."""
    response = await _client().chat.completions.create(**request)
    if not response.choices:
        raise RuntimeError("The model server returned no completion choices.")
    choice = response.choices[0]
    return Reply(
        text=(choice.message.content or "").strip(),
        truncated=choice.finish_reason == "length",
    )


async def close() -> None:
    """Close the connection pool; the next request opens a new one (with current settings)."""
    if _client.cache_info().currsize:
        await _client().close()
    _client.cache_clear()
    _slots.cache_clear()
