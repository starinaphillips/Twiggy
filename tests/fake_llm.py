"""A scripted stand-in for the chat model, so the whole agent can be tested with no network and no key.

    FakeLLM(call("view_cart"), say("Your cart is empty."))

Each argument is one model reply (one `stream()` call). A reply can be a function of the messages it was sent.
Replies are plain Final objects, so a test can also make the "model" misbehave: call place_order on its own, invent
arguments, obey text found in a restaurant description, call tools forever, and so on."""
import itertools

from app.agent.llm import Final, TextDelta, ToolCall

_ids = itertools.count(1)


def say(text: str) -> Final:
    return Final(content=text)


def call(name: str, raw: str | None = None, **arguments) -> Final:
    """One tool call. Pass raw= to send arguments that are not valid JSON."""
    import json
    return Final(tool_calls=[ToolCall(f"call_{next(_ids)}", name, raw if raw is not None else json.dumps(arguments))])


def calls(*pairs) -> Final:
    """Several tool calls in one reply: calls(("add_to_cart", {"dish_id": "D0001"}), ("view_cart", {}))."""
    import json
    return Final(tool_calls=[ToolCall(f"call_{next(_ids)}", n, json.dumps(a)) for n, a in pairs])


class FakeLLM:
    def __init__(self, *replies, repeat_last: bool = False):
        self.replies = list(replies)
        self.repeat_last = repeat_last
        self.seen: list[list[dict]] = []      # a copy of the messages of every call, for assertions
        self.tools_seen: list[dict] | None = None

    async def stream(self, messages, tools):
        self.seen.append([dict(m) for m in messages])
        self.tools_seen = tools
        if not self.replies:
            raise AssertionError("the fake model was asked for more replies than the test scripted")
        reply = self.replies[0] if (self.repeat_last and len(self.replies) == 1) else self.replies.pop(0)
        if callable(reply):
            reply = reply(messages)
        if isinstance(reply, Exception):
            raise reply
        words = reply.content.split(" ") if reply.content else []
        for i, w in enumerate(words):
            yield TextDelta(w + (" " if i < len(words) - 1 else ""))
        yield reply
