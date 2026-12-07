import json

import pytest

from desk.http import HttpError, request_json
from desk.llm.base import LLMError, extract_json, resolve_provider
from desk.llm.xai import XaiLLM


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "headers": headers, "body": json.loads(body) if body else None})
        status, payload = self.responses.pop(0)
        return status, json.dumps(payload).encode()


@pytest.mark.parametrize(
    "text,expected",
    [
        ('{"a": 1}', {"a": 1}),
        ('Here you go:\n```json\n{"a": {"b": [1, 2]}}\n```\nDone.', {"a": {"b": [1, 2]}}),
        ('note {not json} then {"ok": true} trailing', {"ok": True}),
    ],
)
def test_extract_json_tolerates_fences_and_prose(text, expected):
    assert extract_json(text) == expected


@pytest.mark.parametrize("text", ["", "   ", "no json here", "[1, 2, 3]", "{broken"])
def test_extract_json_rejects_non_objects(text):
    with pytest.raises(LLMError):
        extract_json(text)


def chat(content):
    return 200, {"choices": [{"message": {"role": "assistant", "content": content}}]}


def test_xai_request_shape():
    t = FakeTransport([chat('{"verdict": "approve"}')])
    llm = XaiLLM("sk-test", model="grok-test", transport=t)
    assert llm.complete_json("SYS", "USER") == {"verdict": "approve"}
    call = t.calls[0]
    assert call["method"] == "POST" and call["url"] == "https://api.x.ai/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer sk-test"
    assert call["body"]["model"] == "grok-test"
    assert call["body"]["messages"] == [{"role": "system", "content": "SYS"}, {"role": "user", "content": "USER"}]
    assert call["body"]["response_format"] == {"type": "json_object"}
    assert "temperature" not in call["body"]


def test_xai_drops_json_mode_if_the_model_rejects_it():
    t = FakeTransport([(400, {"error": "response_format is not supported"}), chat('{"a": 1}'), chat('{"b": 2}')])
    llm = XaiLLM("k", transport=t)
    assert llm.complete_json("s", "u") == {"a": 1}
    assert "response_format" not in t.calls[1]["body"]
    assert llm.complete_json("s", "u") == {"b": 2}
    assert "response_format" not in t.calls[2]["body"]


def test_xai_errors_become_llm_errors():
    with pytest.raises(LLMError):
        XaiLLM("", transport=FakeTransport([]))
    with pytest.raises(LLMError):
        XaiLLM("k", transport=FakeTransport([(401, {"error": "bad key"})])).complete_json("s", "u")
    with pytest.raises(LLMError):
        XaiLLM("k", transport=FakeTransport([(200, {"choices": []})])).complete_json("s", "u")
    with pytest.raises(LLMError):
        XaiLLM("k", transport=FakeTransport([chat("sorry, no JSON")])).complete_json("s", "u")


def test_xai_list_models():
    t = FakeTransport([(200, {"data": [{"id": "grok-b"}, {"id": "grok-a"}]})])
    assert XaiLLM("k", transport=t).list_models() == ["grok-a", "grok-b"]
    assert t.calls[0]["url"].endswith("/models")


def test_resolve_provider(monkeypatch):
    for var in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    assert resolve_provider("auto") == "mock"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert resolve_provider("auto") == "anthropic"
    monkeypatch.setenv("XAI_API_KEY", "x")
    assert resolve_provider("auto") == "xai"
    assert resolve_provider("mock") == "mock"


def test_http_retries_server_errors_but_not_client_errors():
    t = FakeTransport([(503, {}), (429, {}), (200, {"ok": 1})])
    assert request_json("GET", "https://x.test/a", params={"q": 1, "skip": None}, transport=t, sleep=lambda s: None) == {"ok": 1}
    assert len(t.calls) == 3 and t.calls[0]["url"] == "https://x.test/a?q=1"
    t = FakeTransport([(404, {"error": "nope"}), (200, {})])
    with pytest.raises(HttpError):
        request_json("GET", "https://x.test/a", transport=t, sleep=lambda s: None)
    assert len(t.calls) == 1
