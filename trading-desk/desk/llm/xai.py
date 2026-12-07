"""Grok via the xAI API (OpenAI-compatible chat completions).

Model ids change often; the default comes from XAI_MODEL and `desk doctor`
lists what your key can actually use.
"""

from __future__ import annotations

import os

from ..http import HttpError, Transport, request_json
from .base import LLMError, extract_json

DEFAULT_BASE_URL = "https://api.x.ai/v1"
DEFAULT_MODEL = "grok-4.7"


class XaiLLM:
    def __init__(
        self,
        api_key: str,
        *,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 180.0,
        transport: Transport | None = None,
    ):
        if not api_key:
            raise LLMError("XAI_API_KEY is not set")
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.name = f"xai:{model}"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._transport = transport
        self._json_mode = True

    @classmethod
    def from_env(cls, transport: Transport | None = None) -> "XaiLLM":
        return cls(
            os.environ.get("XAI_API_KEY", ""),
            model=os.environ.get("XAI_MODEL") or DEFAULT_MODEL,
            base_url=os.environ.get("XAI_BASE_URL") or DEFAULT_BASE_URL,
            transport=transport,
        )

    def list_models(self) -> list[str]:
        page = request_json("GET", f"{self.base_url}/models", headers=self._headers, transport=self._transport)
        return sorted(m.get("id", "") for m in (page or {}).get("data") or [])

    def complete_json(self, system: str, user: str, *, seat: str = "", skill: str = "", context: dict | None = None) -> dict:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if self._json_mode:
            body["response_format"] = {"type": "json_object"}
        try:
            resp = self._post(body)
        except HttpError as exc:
            if exc.status == 400 and self._json_mode and "response_format" in exc.body:
                self._json_mode = False  # model rejects JSON mode; rely on the prompt contract
                body.pop("response_format")
                try:
                    resp = self._post(body)
                except HttpError as exc2:
                    raise LLMError(f"xAI request failed: {exc2}") from exc2
            else:
                raise LLMError(f"xAI request failed: {exc}") from exc
        except OSError as exc:
            raise LLMError(f"xAI request failed: {exc}") from exc
        try:
            text = resp["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError("unexpected xAI response shape") from exc
        return extract_json(text or "")

    def _post(self, body: dict) -> dict:
        return request_json(
            "POST",
            f"{self.base_url}/chat/completions",
            headers=self._headers,
            body=body,
            timeout=self.timeout,
            retries=2,
            transport=self._transport,
        )
