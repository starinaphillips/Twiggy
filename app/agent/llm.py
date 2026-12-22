"""The model behind Genie. `LLM` is the small interface the agent loop needs; `OpenAICompatibleLLM` implements it for any
OpenAI-style chat-completions endpoint (LLM_BASE_URL / LLM_API_KEY / LLM_MODEL). Tests use a scripted fake instead."""
from dataclasses import dataclass, field
from typing import AsyncIterator, Protocol

import anyio

from .. import config
from ..errors import TwiggyError
from . import timing

MAX_ATTEMPTS = 2                # one try plus one retry, as before; now each failure is logged
RETRY_WAIT_SECONDS = 0.5
MAX_RETRY_AFTER_SECONDS = 5.0


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str          # raw JSON text exactly as the model wrote it


@dataclass
class TextDelta:
    text: str


@dataclass
class Final:
    """The model's finished reply: some text, some tool calls, or both."""
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


class LLM(Protocol):
    def stream(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[TextDelta | Final]: ...


def configured() -> bool:
    return bool(config.LLM_API_KEY and config.LLM_MODEL)


def _retry_wait(e) -> float:
    """Honour a Retry-After header (seconds), capped, else a short fixed wait."""
    try:
        value = float(e.response.headers.get("retry-after", ""))
        return min(max(value, 0.0), MAX_RETRY_AFTER_SECONDS)
    except (AttributeError, TypeError, ValueError):
        return RETRY_WAIT_SECONDS


class OpenAICompatibleLLM:
    def __init__(self):
        if not configured():
            raise TwiggyError("llm_not_configured",
                              "The chat model is not set up. Set LLM_API_KEY and LLM_MODEL (and LLM_BASE_URL for "
                              "providers other than OpenAI) on the server.")
        from openai import AsyncOpenAI
        self.client = AsyncOpenAI(api_key=config.LLM_API_KEY, base_url=config.LLM_BASE_URL or None,
                                  timeout=config.LLM_TIMEOUT_SECONDS, max_retries=0)

    async def _open(self, messages, tools):
        """Start the streamed request. Retries once on rate limits, timeouts, connection errors and 5xx, and logs
        every failure (class and status only, never the message) so slow or throttled runs are visible."""
        import openai
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                timing.notify("request")
                extra = {"extra_body": {"reasoning_effort": config.LLM_REASONING_EFFORT}} if config.LLM_REASONING_EFFORT else {}
                return await self.client.chat.completions.create(
                    model=config.LLM_MODEL, messages=messages, tools=tools or None, stream=True,
                    temperature=config.LLM_TEMPERATURE, **extra)
            except openai.APIStatusError as e:
                status = e.status_code
                kind = "rate_limited" if status == 429 else "http_error"
                retryable = status in (408, 409, 429) or status >= 500
                wait = _retry_wait(e) if retryable and attempt < MAX_ATTEMPTS else None
                timing.api_event(kind, status, type(e).__name__, attempt, wait)
                if wait is None:
                    raise
            except (openai.APIConnectionError, openai.APITimeoutError) as e:     # timeout is a connection error
                wait = RETRY_WAIT_SECONDS if attempt < MAX_ATTEMPTS else None
                timing.api_event("connection", None, type(e).__name__, attempt, wait)
                if wait is None:
                    raise
            await anyio.sleep(wait)

    async def stream(self, messages: list[dict], tools: list[dict]):
        try:
            response = await self._open(messages, tools)
            text: list[str] = []
            calls: dict[int, dict] = {}
            async for chunk in response:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta.content:
                    text.append(delta.content)
                    yield TextDelta(delta.content)
                for tc in delta.tool_calls or []:
                    slot = calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                    if tc.id:
                        slot["id"] = tc.id
                    if tc.function and tc.function.name:
                        slot["name"] += tc.function.name
                    if tc.function and tc.function.arguments:
                        slot["arguments"] += tc.function.arguments
            yield Final("".join(text), [ToolCall(c["id"] or f"call_{i}", c["name"], c["arguments"] or "{}")
                                        for i, c in sorted(calls.items())])
        except TwiggyError:
            raise
        except Exception as e:      # network, auth, rate limit, bad model name ...: one clear message, no key in it
            status = getattr(e, "status_code", None)            # an HTTP status is safe to show; the message text is not
            raise TwiggyError("llm_error", f"The chat model did not answer ({type(e).__name__}"
                                           f"{f', HTTP {status}' if status else ''}). "
                                           "Check LLM_BASE_URL, LLM_API_KEY and LLM_MODEL, then try again.") from e
