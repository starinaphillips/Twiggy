"""Timing logs for one chat turn, printed to the server terminal (stderr) only.

What is logged: the turn tag (user id + turn number), milliseconds, tool NAMES, success flags, error codes, and the
class/status of model-API failures. What is never logged: messages, tool arguments or results, prompts, URLs, keys,
exception text. Nothing here is sent to the browser.
"""
import logging
import sys
import time
from contextvars import ContextVar

log = logging.getLogger("twiggy.timing")
if not log.handlers:
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter("%(asctime)s TIMING %(message)s", "%H:%M:%S"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)
    log.propagate = False            # one copy, in the terminal; not mixed into other handlers

_listeners: list = []


def add_listener(fn) -> None:
    """fn(kind, status): kind is "request" (a model API attempt started), "rate_limited", "http_error" or "connection".
    Used by scripts/eval.py to count real model-API requests and 429s. Never receives text or keys."""
    _listeners.append(fn)


def remove_listener(fn) -> None:
    if fn in _listeners:
        _listeners.remove(fn)


def notify(kind: str, status: int | None = None) -> None:
    for fn in list(_listeners):
        try:
            fn(kind, status)
        except Exception:        # a broken listener must never break a chat turn
            pass


_current: ContextVar["TurnTimer | None"] = ContextVar("twiggy_turn_timer", default=None)


def ms_since(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)


class TurnTimer:
    def __init__(self, tag: str):
        self.tag = tag
        self.t0 = time.perf_counter()
        self.first_token_ms: int | None = None
        self.model_calls = 0
        self.tool_calls = 0
        self.rate_limited = 0
        self.retries = 0
        self.api_errors = 0
        self._model_t0 = 0.0
        self._model_first: int | None = None

    # -- model calls
    def model_start(self) -> None:
        self.model_calls += 1
        self._model_t0 = time.perf_counter()
        self._model_first = None

    def token(self) -> None:
        if self._model_first is None:
            self._model_first = ms_since(self._model_t0)
        if self.first_token_ms is None:
            self.first_token_ms = ms_since(self.t0)
            log.info("%s first streamed token after %d ms (since the user's message)", self.tag, self.first_token_ms)

    def model_end(self, tool_calls: int, ok: bool = True) -> None:
        first = f"{self._model_first} ms" if self._model_first is not None else "none (no text)"
        log.info("%s model call #%d: %d ms, first token %s, %d tool call(s) requested%s", self.tag, self.model_calls,
                 ms_since(self._model_t0), first, tool_calls, "" if ok else ", FAILED")

    # -- tool calls
    def tool(self, name: str, t0: float, ok: bool, code: str = "", blocked: bool = False) -> None:
        self.tool_calls += 1
        extra = " BLOCKED by the gate" if blocked else ("" if ok else f" failed ({code or 'error'})")
        log.info("%s tool %s: %d ms%s", self.tag, name, ms_since(t0), extra)

    # -- model API events (called from llm.py)
    def api_event(self, kind: str, status: int | None, error: str, attempt: int, wait_s: float | None) -> None:
        self.api_errors += 1
        if kind == "rate_limited":
            self.rate_limited += 1
        if wait_s is not None:
            self.retries += 1
        what = "RATE LIMITED (HTTP 429)" if kind == "rate_limited" else f"error {status or error}"
        retry = f"; retrying in {wait_s:.1f}s (attempt {attempt + 1})" if wait_s is not None else "; giving up"
        log.warning("%s model API %s on attempt %d%s", self.tag, what, attempt, retry)

    def finish(self, status: str) -> None:
        first = f"{self.first_token_ms} ms" if self.first_token_ms is not None else "none"
        log.info("%s turn %s: total %d ms, first token %s, %d model call(s), %d tool call(s), "
                 "rate-limited %d, retried %d", self.tag, status, ms_since(self.t0), first, self.model_calls,
                 self.tool_calls, self.rate_limited, self.retries)


def start(tag: str) -> TurnTimer:
    t = TurnTimer(tag)
    _current.set(t)
    return t


def activate(t: "TurnTimer | None") -> None:
    _current.set(t)


def api_event(kind: str, status: int | None, error: str, attempt: int, wait_s: float | None) -> None:
    notify(kind, status)
    t = _current.get()
    if t is not None:
        t.api_event(kind, status, error, attempt, wait_s)
    else:
        log.warning("model API %s (status %s) on attempt %d", kind, status, attempt)
