"""Timing logs: what is printed for a chat turn, and that nothing secret ever is."""
import io
import logging
from types import SimpleNamespace

import httpx
import openai
import pytest

from app import config
from app.agent import llm as llm_mod
from app.agent import timing
from tests.fake_llm import FakeLLM, call, say
from tests.test_agent import Chat, conn, new_user, world  # noqa: F401  (fixtures)

SECRET_TEXT = "MY-PRIVATE-MESSAGE-4242"
KEY = "FAKE-VALUE-not-a-key-456"


@pytest.fixture()
def logged():
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    h.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    timing.log.addHandler(h)
    yield buf
    timing.log.removeHandler(h)


def test_a_turn_logs_model_tool_and_first_token_times(conn, logged):
    uid = new_user(conn)
    Chat(uid).say(SECRET_TEXT, FakeLLM(call("search_restaurants", query=SECRET_TEXT), say("Here you go.")))
    out = logged.getvalue()
    assert f"[user {uid} turn 1] model call #1:" in out and "1 tool call(s) requested" in out
    assert "model call #2:" in out and "first token" in out
    assert "tool search_restaurants:" in out and " ms" in out
    assert "first streamed token after" in out
    assert "turn ok: total" in out and "2 model call(s), 1 tool call(s), rate-limited 0, retried 0" in out
    assert SECRET_TEXT not in out and "Here you go" not in out          # no message text, no tool arguments


def test_blocked_and_failed_tools_are_marked(conn, logged):
    uid = new_user(conn)
    Chat(uid).say("order", FakeLLM(call("place_order"), call("get_menu", restaurant_id="R999"), say("ok")))
    out = logged.getvalue()
    assert "tool place_order:" in out and "BLOCKED by the gate" in out
    assert "tool get_menu:" in out and "failed (" in out


class _Stream:
    def __init__(self, text):
        self.text = text

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        d = SimpleNamespace(content=self.text, tool_calls=None)
        yield SimpleNamespace(choices=[SimpleNamespace(delta=d)])


class _Completions:
    def __init__(self, failures, text="Hello"):
        self.failures, self.text, self.calls = list(failures), text, 0

    async def create(self, **kw):
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return _Stream(self.text)


def make_llm(failures, text="Hello"):
    comp = _Completions(failures, text)
    obj = object.__new__(llm_mod.OpenAICompatibleLLM)
    obj.client = SimpleNamespace(chat=SimpleNamespace(completions=comp))
    return obj, comp


def status_error(code, headers=None):
    req = httpx.Request("POST", "http://example.invalid/v1/chat/completions")
    resp = httpx.Response(code, request=req, headers=headers or {}, text=f"secret body {KEY}")
    cls = openai.RateLimitError if code == 429 else openai.InternalServerError if code >= 500 else openai.APIStatusError
    return cls(f"Error code: {code} {KEY}", response=resp, body=None)


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch):
    waited = []

    async def fake_sleep(s):
        waited.append(s)
    monkeypatch.setattr(llm_mod.anyio, "sleep", fake_sleep)
    return waited


def test_rate_limit_then_success_is_logged_as_rate_limited_and_retried(conn, logged, no_real_sleep, monkeypatch):
    monkeypatch.setattr(config, "LLM_MODEL", "m")
    uid = new_user(conn)
    model, comp = make_llm([status_error(429, {"retry-after": "2"})])
    ev = Chat(uid).say("hi", model)
    assert comp.calls == 2 and no_real_sleep == [2.0]                  # honoured Retry-After
    assert [e["data"]["text"] for e in ev if e["event"] == "token"] == ["Hello"]
    out = logged.getvalue()
    assert "RATE LIMITED (HTTP 429) on attempt 1; retrying in 2.0s (attempt 2)" in out
    assert "rate-limited 1, retried 1" in out and "turn ok" in out
    assert KEY not in out and "secret body" not in out


def test_server_error_and_connection_error_are_retried_once(conn, logged):
    uid = new_user(conn)
    model, comp = make_llm([status_error(503)])
    Chat(uid).say("hi", model)
    assert comp.calls == 2 and "model API error 503 on attempt 1; retrying" in logged.getvalue()
    model, comp = make_llm([openai.APIConnectionError(request=httpx.Request("POST", "http://x"))])
    Chat(uid).say("hi", model)
    assert comp.calls == 2 and "model API error APIConnectionError on attempt 1; retrying" in logged.getvalue()


def test_giving_up_after_the_retry_is_logged_and_the_turn_fails_cleanly(conn, logged):
    uid = new_user(conn)
    model, comp = make_llm([status_error(429), status_error(429)])
    ev = Chat(uid).say("hi", model)
    assert comp.calls == 2
    assert [e["event"] for e in ev][-1] == "error" and ev[-1]["data"]["error"] == "llm_error"
    out = logged.getvalue()
    assert "attempt 2; giving up" in out and "model call #1:" in out and "FAILED" in out
    assert "turn failed (llm_error)" in out and "rate-limited 2, retried 1" in out
    assert KEY not in out


def test_a_plain_400_is_not_retried(conn, logged):
    uid = new_user(conn)
    model, comp = make_llm([status_error(400)])
    Chat(uid).say("hi", model)
    assert comp.calls == 1 and "giving up" in logged.getvalue()


def test_timing_lines_never_reach_the_browser_stream(conn):
    uid = new_user(conn)
    ev = Chat(uid).say("hi", FakeLLM(say("Hello")))
    assert "TIMING" not in repr(ev) and "total" not in repr([e for e in ev if e["event"] != "done"])
