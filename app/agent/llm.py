"""The model behind Genie. `LLM` is the small interface the agent loop needs; `OpenAICompatibleLLM` implements it for any
OpenAI-style chat-completions endpoint (LLM_BASE_URL / LLM_API_KEY / LLM_MODEL). Tests use a scripted fake instead."""
from dataclasses import dataclass, field
from typing import AsyncIterator, Protocol

from .. import config
from ..errors import TwiggyError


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


class OpenAICompatibleLLM:
    def __init__(self):
        if not configured():
            raise TwiggyError("llm_not_configured",
                              "The chat model is not set up. Set LLM_API_KEY and LLM_MODEL (and LLM_BASE_URL for "
                              "providers other than OpenAI) on the server.")
        from openai import AsyncOpenAI
        self.client = AsyncOpenAI(api_key=config.LLM_API_KEY, base_url=config.LLM_BASE_URL or None,
                                  timeout=config.LLM_TIMEOUT_SECONDS, max_retries=1)

    async def stream(self, messages: list[dict], tools: list[dict]):
        try:
            response = await self.client.chat.completions.create(
                model=config.LLM_MODEL, messages=messages, tools=tools or None, stream=True,
                temperature=config.LLM_TEMPERATURE)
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
            raise TwiggyError("llm_error", f"The chat model did not answer ({type(e).__name__}). "
                                           "Check LLM_BASE_URL, LLM_API_KEY and LLM_MODEL, then try again.") from e
