"""Model-client plumbing shared by every brain."""

from __future__ import annotations

import json
import os
from typing import Protocol


class LLMError(RuntimeError):
    """A model call failed or returned something unusable."""


class LLMClient(Protocol):
    name: str

    def complete_json(self, system: str, user: str, *, seat: str = "", skill: str = "", context: dict | None = None) -> dict:
        """Return the model's reply parsed as a JSON object."""


def extract_json(text: str) -> dict:
    """Pull the first JSON object out of a model reply (tolerates fences and prose)."""
    if not text or not text.strip():
        raise LLMError("empty model reply")
    decoder = json.JSONDecoder()
    start = text.find("{")
    while start != -1:
        try:
            value, _ = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            start = text.find("{", start + 1)
            continue
        if isinstance(value, dict):
            return value
        start = text.find("{", start + 1)
    raise LLMError("model reply contained no JSON object")


def resolve_provider(requested: str) -> str:
    """Turn 'auto' into a concrete provider based on which credentials exist."""
    if requested != "auto":
        return requested
    if os.environ.get("XAI_API_KEY"):
        return "xai"
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "anthropic"
    return "mock"


def make_llm(requested: str = "auto") -> LLMClient:
    provider = resolve_provider(requested)
    if provider == "mock":
        from .mock import MockLLM

        return MockLLM()
    if provider == "xai":
        from .xai import XaiLLM

        return XaiLLM.from_env()
    if provider == "anthropic":
        from .anthropic_client import AnthropicLLM

        return AnthropicLLM()
    raise ValueError(f"unknown llm provider: {requested}")
