"""
LLM client for OpenAI-compatible APIs (Z.AI/GLM and HF Router).
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import time
from pathlib import Path
from typing import Iterator, List, Optional

import openai
from dotenv import load_dotenv
from openai import OpenAI

project_root = Path(__file__).resolve().parents[2]
env_file = project_root / ".env"
if env_file.exists():
    load_dotenv(env_file)


# Z.AI / GLM: set LLM_BASE_URL + LLM_API_KEY to use glm-4.7-flash etc.
LLM_BASE_URL = os.getenv("LLM_BASE_URL")
LLM_API_KEY = os.getenv("LLM_API_KEY")
LLM_MODEL = os.getenv("LLM_MODEL") or "glm-4.7-flash"

# HF Router (for tutor chat). docker-compose passes unset variables as empty strings.
HF_ROUTER_BASE_URL = os.getenv("HF_ROUTER_BASE_URL") or "https://router.huggingface.co/v1"
HF_ROUTER_API_KEY = os.getenv("HF_ROUTER_API_KEY") or os.getenv("HF_TOKEN")
HF_ROUTER_MODEL = os.getenv("HF_ROUTER_MODEL") or "MiniMaxAI/MiniMax-M2.7:fireworks-ai"

logger = logging.getLogger(__name__)

DEFAULT_ATTEMPTS = 3
BACKOFF_BASE_SECONDS = 1.0


class LLMError(RuntimeError):
    """The provider failed or returned nothing usable."""


def _is_retryable(exc: Exception) -> bool:
    if isinstance(
        exc,
        (
            openai.RateLimitError,
            openai.APITimeoutError,
            openai.APIConnectionError,
            openai.InternalServerError,
        ),
    ):
        return True
    # Z.AI reports concurrency limits with its own code (1302) rather than a 429.
    text = str(exc).lower()
    return "concurrency" in text or "1302" in text


class LLMClient:
    """OpenAI-compatible chat client (Z.AI/GLM, HF Router, etc.)."""

    def __init__(
        self,
        model_name: Optional[str] = None,
        api_token: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        self.model_name = model_name or LLM_MODEL
        self.base_url = base_url or (LLM_BASE_URL or "")
        api_key = api_token or (LLM_API_KEY or "")

        if not self.base_url or not api_key:
            raise ValueError(
                "API base_url and key required. Set LLM_BASE_URL + LLM_API_KEY (for Z.AI) "
                "or pass them explicitly."
            )
        # Retries live in complete(); the SDK's own retries would multiply them.
        self.client = OpenAI(
            base_url=self.base_url,
            api_key=api_key,
            timeout=60.0,
            max_retries=0,
        )

    def _request_kwargs(
        self,
        prompt: str,
        *,
        max_tokens: int,
        temperature: float,
        top_p: float,
        stop: Optional[List[str]],
    ) -> dict:
        kwargs: dict = {
            "model": self.model_name,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": temperature,
            "top_p": top_p,
            # Z.AI supports only one stop word; pass at most one.
            "stop": stop[:1] if stop else None,
        }
        # Z.AI: disable thinking so the model returns directly in content.
        if "z.ai" in self.base_url.lower():
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        return kwargs

    def complete(
        self,
        prompt: str,
        max_tokens: int = 2048,
        temperature: float = 0.7,
        top_p: float = 0.9,
        stop: Optional[List[str]] = None,
        response_format: Optional[dict] = None,
        timeout: Optional[float] = None,
        max_attempts: int = DEFAULT_ATTEMPTS,
    ) -> str:
        """Return the model's text; raise LLMError on failure or empty output.

        Rate limits, timeouts, connection errors and 5xx are retried with
        exponential backoff and jitter; anything else fails immediately.
        """
        kwargs = self._request_kwargs(
            prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            top_p=top_p,
            stop=stop,
        )
        if response_format is not None:
            kwargs["response_format"] = response_format
        if timeout is not None:
            kwargs["timeout"] = timeout

        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                response = self.client.chat.completions.create(**kwargs)
                text = _extract_text(response)
            except Exception as exc:
                last_error = exc
                if not _is_retryable(exc) or attempt == max_attempts:
                    break
                delay = BACKOFF_BASE_SECONDS * 2 ** (attempt - 1) + random.uniform(0, 1)
                logger.warning(
                    "LLM call failed (%s); retry %d/%d in %.1fs",
                    type(exc).__name__,
                    attempt,
                    max_attempts - 1,
                    delay,
                )
                time.sleep(delay)
                continue

            if text:
                return text
            finish = getattr(response.choices[0], "finish_reason", "?") if response.choices else "?"
            raise LLMError(f"Model returned empty content (finish_reason={finish})")

        raise LLMError(f"LLM request failed: {type(last_error).__name__}") from last_error

    async def acomplete(self, prompt: str, **kwargs) -> str:
        """complete() without blocking the event loop."""
        return await asyncio.to_thread(self.complete, prompt, **kwargs)

    def generate_single(
        self,
        prompt: str,
        max_tokens: int = 2048,
        temperature: float = 0.7,
        top_p: float = 0.9,
        stop: Optional[List[str]] = None,
        max_retries: int = DEFAULT_ATTEMPTS,
        response_format: Optional[dict] = None,
        timeout: Optional[float] = None,
    ) -> str:
        """Like complete(), but returns "" on failure. For batch scripts that skip bad items."""
        try:
            return self.complete(
                prompt,
                max_tokens=max_tokens,
                temperature=temperature,
                top_p=top_p,
                stop=stop,
                response_format=response_format,
                timeout=timeout,
                max_attempts=max_retries,
            )
        except LLMError as exc:
            logger.warning("LLM call skipped: %s", exc)
            return ""

    def generate(self, prompts: List[str], *args, **kwargs) -> List[str]:
        """generate_single for each prompt, in order."""
        return [self.generate_single(prompt, *args, **kwargs) for prompt in prompts]

    def stream(
        self,
        prompt: str,
        max_tokens: int = 2048,
        temperature: float = 0.7,
        top_p: float = 0.9,
        stop: Optional[List[str]] = None,
    ) -> Iterator[str]:
        """Yield text chunks; raise LLMError if the stream cannot start or breaks."""
        kwargs = self._request_kwargs(
            prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            top_p=top_p,
            stop=stop,
        )
        try:
            response = self.client.chat.completions.create(stream=True, **kwargs)
            for chunk in response:
                if chunk.choices and chunk.choices[0].delta.content is not None:
                    yield chunk.choices[0].delta.content
        except Exception as exc:
            raise LLMError(f"LLM stream failed: {type(exc).__name__}") from exc


def _extract_text(response) -> str:
    if not response.choices:
        return ""
    message = response.choices[0].message
    text = (message.content or "").strip()
    # Z.AI may put output in reasoning_content when thinking is enabled.
    if not text:
        text = (getattr(message, "reasoning_content", None) or "").strip()
    return text


def create_client(
    model_name: Optional[str] = None,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
) -> LLMClient:
    """Create a Z.AI/GLM client from env vars or explicit args."""
    return LLMClient(
        model_name=model_name,
        api_token=api_key,
        base_url=base_url,
    )


def create_tutor_client(
    model_name: Optional[str] = None,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
) -> LLMClient:
    """Create an HF Router client for the tutor chat."""
    key = api_key or HF_ROUTER_API_KEY
    url = base_url or HF_ROUTER_BASE_URL
    model = model_name or HF_ROUTER_MODEL
    if not key:
        raise ValueError(
            "HF Router API key required. Set HF_ROUTER_API_KEY or HF_TOKEN env var."
        )
    return LLMClient(
        model_name=model,
        api_token=key,
        base_url=url,
    )
