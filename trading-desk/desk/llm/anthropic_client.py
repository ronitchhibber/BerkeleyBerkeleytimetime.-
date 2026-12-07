"""Optional alternative brain: Claude through the official Anthropic SDK.

Install with `pip install anthropic`. Credentials resolve the SDK's usual way
(`ant auth login` profile, or ANTHROPIC_API_KEY).
"""

from __future__ import annotations

import os

from .base import LLMError, extract_json

DEFAULT_MODEL = "claude-opus-5-5"


class AnthropicLLM:
    def __init__(self, model: str | None = None, effort: str = "medium", max_tokens: int = 16000):
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover - depends on the optional extra
            raise LLMError("the anthropic brain needs `pip install anthropic`") from exc
        self._anthropic = anthropic
        self._client = anthropic.Anthropic()
        self.model = model or os.environ.get("ANTHROPIC_MODEL") or DEFAULT_MODEL
        self.effort = effort
        self.max_tokens = max_tokens
        self.name = f"anthropic:{self.model}"

    def complete_json(self, system: str, user: str, *, seat: str = "", skill: str = "", context: dict | None = None) -> dict:
        anthropic = self._anthropic
        try:
            # Server-side refusal fallbacks are on: if the primary model declines,
            # the API re-runs the request on a fallback model inside the same call.
            response = self._client.beta.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": self.effort},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.RateLimitError as exc:
            raise LLMError(f"Anthropic rate limit: {exc}") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Anthropic API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError(f"Anthropic connection error: {exc}") from exc
        if response.stop_reason == "refusal":
            raise LLMError("model declined the request")
        if response.stop_reason == "max_tokens":
            raise LLMError("model reply was cut off at max_tokens")
        text = "".join(block.text for block in response.content if block.type == "text")
        return extract_json(text)
