"""OpenAI-compatible async LLM client (Ollama / LM Studio / C-DAC Gemma) and deterministic MockLLM."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from openai import AsyncOpenAI
from pydantic import BaseModel

from kintsugi_qa.logging import get_logger

logger = get_logger(__name__)


class LLMResponse(BaseModel):
    """Structured response metadata from a single LLM completion call."""

    text: str
    latency_ms: int
    prompt_tokens: int = 0
    completion_tokens: int = 0


class LLMClient(Protocol):
    """Protocol implemented by both OpenAICompatLLM and MockLLM."""

    # Complete a system + user prompt pair and return text with latency/token metrics.
    async def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.1,
    ) -> LLMResponse: ...


class OpenAICompatLLM:
    """Async client for any OpenAI-compatible local or hosted model endpoint."""

    # Configure endpoint URL, API key, model name, and timeout from env or explicit args.
    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout_seconds: float | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        cfg = os.environ if env is None else env
        self.base_url = base_url or cfg.get("LLM_BASE_URL", "http://localhost:11434/v1")
        self.model = model or cfg.get("LLM_MODEL", "gemma2:9b")
        key = api_key or cfg.get("LLM_API_KEY", "local-dev")
        timeout = timeout_seconds or float(cfg.get("LLM_TIMEOUT_SECONDS", "30"))
        self._client = AsyncOpenAI(base_url=self.base_url, api_key=key, timeout=timeout, max_retries=5)

    # Send a low-temperature chat completion request and log latency + token counts.
    async def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.1,
    ) -> LLMResponse:
        start = time.perf_counter()
        resp = await self._client.chat.completions.create(
            model=self.model,
            temperature=temperature,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        )
        latency_ms = int((time.perf_counter() - start) * 1000)
        text = resp.choices[0].message.content or ""
        usage = resp.usage
        p_tok = int(usage.prompt_tokens) if usage and usage.prompt_tokens else 0
        c_tok = int(usage.completion_tokens) if usage and usage.completion_tokens else 0
        logger.info("llm_call model=%s latency_ms=%d tokens=%d", self.model, latency_ms, p_tok + c_tok)
        return LLMResponse(text=text, latency_ms=latency_ms, prompt_tokens=p_tok, completion_tokens=c_tok)


class MockLLM:
    """Deterministic scripted LLM client for fast unit tests, CI, and offline evals."""

    # Initialize with a sequence of raw strings or dicts serialized to JSON per call.
    def __init__(self, responses: Sequence[str | dict[str, Any]], latency_ms: int = 12) -> None:
        self._queue = [r if isinstance(r, str) else json.dumps(r) for r in responses]
        self._latency_ms = latency_ms
        self.calls: list[tuple[str, str]] = []

    # Pop and return the next scripted response (reusing the last item if exhausted).
    async def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.1,
    ) -> LLMResponse:
        self.calls.append((system_prompt, user_prompt))
        if not self._queue:
            return LLMResponse(text="{}", latency_ms=self._latency_ms)
        text = self._queue.pop(0) if len(self._queue) > 1 else self._queue[0]
        return LLMResponse(text=text, latency_ms=self._latency_ms, prompt_tokens=80, completion_tokens=40)
