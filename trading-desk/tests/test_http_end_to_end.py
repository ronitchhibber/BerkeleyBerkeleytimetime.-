"""Runs the six seats against a local HTTP server that speaks the chat-completions
shape, so the real urllib transport and the real prompts are exercised together."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from desk.config import DeskConfig, RiskConfig
from desk.llm.mock import MockLLM
from desk.llm.xai import XaiLLM
from desk.research import ResearchDesk

from test_research import UNIVERSE


class Handler(BaseHTTPRequestHandler):
    seen: list[dict] = []

    def log_message(self, *args):  # keep test output quiet
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Handler.seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        system, user = (m["content"] for m in body["messages"])
        skill = user.split("\n", 1)[0].removeprefix("Run skill: ").strip()
        context = json.loads(user.split("INPUT (JSON):\n", 1)[1])
        reply = MockLLM().complete_json(system, user, skill=skill, context=context)
        # Answer the way chat models often do: prose around a fenced JSON block.
        content = f"Here is the result.\n```json\n{json.dumps(reply)}\n```"
        payload = json.dumps({"choices": [{"message": {"role": "assistant", "content": content}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.fixture
def server(monkeypatch):
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    Handler.seen = []
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}/v1"
    httpd.shutdown()


def test_six_seats_over_real_http(server, tmp_path):
    llm = XaiLLM("sk-local", model="grok-local", base_url=server)
    desk = ResearchDesk(llm, DeskConfig(), RiskConfig(), workspace=tmp_path)
    brief = desk.morning("2026-06-01", UNIVERSE)
    assert brief.source == "desk:xai:grok-local" and not brief.no_trade_day
    assert brief.tickers["AAA"].bias == "long" and brief.tickers["CCC"].bias == "avoid"
    assert len(Handler.seen) == 6
    assert all(c["path"] == "/v1/chat/completions" and c["auth"] == "Bearer sk-local" for c in Handler.seen)
    systems = [c["body"]["messages"][0]["content"] for c in Handler.seen]
    assert [s.split(",")[0] for s in systems] == [
        "You are Market Scanner", "You are Catalyst Analyst", "You are Sentiment Tracker",
        "You are Setup Analyst", "You are Risk Manager", "You are Desk Lead",
    ]
    assert all("HARD LIMITS" in s and "API mode" in s for s in systems)
