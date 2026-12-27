"""One user message -> a stream of events. The loop: ask the model; if it wants tools, run them (through the gate for
place_order) and ask again; stop when it answers in plain text, or when a step limit is hit.

Events are dicts {"event": name, "data": {...}}:
  start, token, tool_call, tool_result, catalog, cart, preview, order, done, error
"""
import json
import time
from typing import AsyncIterator

import anyio

from .. import config, core, db
from ..errors import TwiggyError
from . import gate as gate_mod
from . import timing
from .llm import LLM, Final, TextDelta
from .prompt import system_prompt
from .store import Conversation
from .slim import HISTORY_MARK, compress_result
from .tools import Outcome, ToolBridge, public_data
from .trace import describe_call, describe_result

EMPTY_REPLY_NUDGE = "You gave no answer. Reply to the user in one or two sentences using the tool results above."
EMPTY_REPLY_FALLBACK = ("I couldn't put an answer together for that. Tell me a dish, a cuisine or a restaurant and "
                        "I'll search again.")

CART_TOOLS = {"add_to_cart", "remove_from_cart", "clear_cart", "view_cart"}


def _profile(user_id: int) -> dict | None:
    conn = db.connect()
    try:
        return core.profile_view(conn, user_id)
    except TwiggyError:
        return None
    finally:
        conn.close()


def _repair(conv: Conversation) -> None:
    """If a turn was cut short (client left, error) make sure every tool call has an answer, so the next turn is valid."""
    for i in range(len(conv.messages) - 1, -1, -1):
        m = conv.messages[i]
        if m["role"] == "assistant" and m.get("tool_calls"):
            answered = {x.get("tool_call_id") for x in conv.messages[i + 1:] if x["role"] == "tool"}
            for tc in m["tool_calls"]:
                if tc["id"] not in answered:
                    conv.messages.append({"role": "tool", "tool_call_id": tc["id"],
                                          "content": "CANCELLED: this step did not run."})
            return
        if m["role"] == "user":
            return


def compact_history(messages: list[dict]) -> None:
    """Shrink every tool result in the history (all of it belongs to earlier turns) to ids, names and prices. Done in
    place at the start of a new turn, so the model still sees what it offered ("add one" works) at a fraction of the
    size. Results of the current turn stay in full until the turn is over."""
    names = {}
    for m in messages:
        for tc in m.get("tool_calls") or []:
            names[tc["id"]] = tc["function"]["name"]
    for m in messages:
        if m["role"] == "tool" and not str(m.get("content", "")).startswith(HISTORY_MARK):
            m["content"] = compress_result(names.get(m.get("tool_call_id"), ""), str(m.get("content", "")))


async def run_turn(llm: LLM, bridge: ToolBridge, conv: Conversation, user_id: int, text: str) -> AsyncIterator[dict]:
    state = conv.gate
    state.turn += 1
    compact_history(conv.messages)
    conv.messages.append({"role": "user", "content": text})
    yield {"event": "start", "data": {"turn": state.turn}}
    tool_calls_made = 0
    timer = timing.start(f"[user {user_id} turn {state.turn}]")
    outcome_word = "ok"
    try:
        specs = await bridge.specs()
        system = {"role": "system", "content": system_prompt(await anyio.to_thread.run_sync(_profile, user_id))}
        for _step in range(config.AGENT_MAX_LLM_STEPS):
            final = Final()
            timing.activate(timer)
            timer.model_start()
            try:
                async for item in llm.stream([system] + conv.messages, specs):
                    if isinstance(item, TextDelta):
                        if item.text:
                            timer.token()
                            yield {"event": "token", "data": {"text": item.text}}
                    else:
                        final = item
            except BaseException:
                timer.model_end(0, ok=False)
                raise
            timer.model_end(len(final.tool_calls))
            assistant: dict = {"role": "assistant", "content": final.content or None}
            if final.tool_calls:
                assistant["tool_calls"] = [{"id": c.id, "type": "function",
                                            "function": {"name": c.name, "arguments": c.arguments}}
                                           for c in final.tool_calls]
            conv.messages.append(assistant)
            if not final.tool_calls:
                if not (final.content or "").strip():
                    # never end a turn without text: one more call (no tools, so it cannot act), then a fixed message
                    conv.messages.pop()
                    text_out = ""
                    timer.model_start()
                    try:
                        async for item in llm.stream([system] + conv.messages + [{"role": "user", "content": EMPTY_REPLY_NUDGE}], []):
                            if isinstance(item, TextDelta):
                                if item.text:
                                    text_out += item.text
                                    yield {"event": "token", "data": {"text": item.text}}
                    except BaseException:
                        timer.model_end(0, ok=False)
                        raise
                    timer.model_end(0)
                    if text_out.strip():
                        note = "empty_reply_recovered"
                    else:
                        note = "empty_reply_fallback"
                        text_out = EMPTY_REPLY_FALLBACK
                        yield {"event": "token", "data": {"text": text_out}}
                    conv.messages.append({"role": "assistant", "content": text_out})
                    yield {"event": "note", "data": {"note": note}}
                conv.trim()
                yield {"event": "done", "data": {"turn": state.turn, "tool_calls": tool_calls_made}}
                return

            for call in final.tool_calls:
                tool_calls_made += 1
                try:
                    args = json.loads(call.arguments or "{}")
                    if not isinstance(args, dict):
                        raise ValueError("arguments must be a JSON object")
                except ValueError:
                    args = None
                yield {"event": "tool_call", "data": {"id": call.id, "name": call.name, "arguments": args or {},
                                                      "label": describe_call(call.name, args or {})}}
                blocked = False
                tool_t0 = time.perf_counter()
                if tool_calls_made > config.AGENT_MAX_TOOL_CALLS:
                    outcome = Outcome(False, "TOO_MANY_CALLS: Too many tool calls for one message. Answer the user "
                                             "now with what you have.", None, "TOO_MANY_CALLS")
                    blocked = True
                elif args is None:
                    outcome = Outcome(False, "INVALID_ARGUMENTS: The arguments were not a JSON object.", None,
                                      "INVALID_ARGUMENTS")
                elif call.name == "place_order":
                    decision = gate_mod.check_place_order(state, text)
                    if decision.allowed:
                        outcome = await bridge.call("place_order", decision.arguments, user_id, hint=text)
                    else:
                        outcome = Outcome(False, f"{decision.code}: {decision.message}", None, decision.code)
                        blocked = True
                else:
                    outcome = await bridge.call(call.name, args, user_id, hint=text)
                timer.tool(call.name, tool_t0, outcome.ok, outcome.error_code or "", blocked)
                if not blocked and args is not None:
                    gate_mod.record_result(state, call.name, outcome.ok, outcome.data, outcome.error_code)

                yield {"event": "tool_result", "data": {
                    "id": call.id, "name": call.name, "ok": outcome.ok, "blocked": blocked,
                    "error_code": outcome.error_code or None,
                    "summary": describe_result(call.name, outcome.ok, outcome.data, outcome.error_code, outcome.text)}}
                conv.messages.append({"role": "tool", "tool_call_id": call.id, "content": outcome.text})

                if outcome.ok and outcome.data is not None:
                    shown = public_data(call.name, outcome.data)
                    if call.name in CART_TOOLS:
                        yield {"event": "cart", "data": shown}
                    elif call.name in ("search_restaurants", "get_menu"):
                        # the web app draws dish cards from this data, never from the model's wording
                        yield {"event": "catalog", "data": {"id": call.id, "tool": call.name, "result": shown}}
                    elif call.name == "preview_order":
                        yield {"event": "preview", "data": shown}
                    elif call.name in ("place_order", "track_order", "cancel_order"):
                        yield {"event": "order", "data": shown}
                        if call.name in ("place_order", "cancel_order"):
                            cart = await bridge.call("view_cart", {}, user_id)
                            if cart.ok:
                                yield {"event": "cart", "data": cart.data}

        # the model kept asking for tools and never answered
        conv.messages.append({"role": "assistant", "content": "Sorry, I got stuck on that. Could you say it another way?"})
        yield {"event": "token", "data": {"text": "Sorry, I got stuck on that. Could you say it another way?"}}
        outcome_word = "hit the step limit"
        yield {"event": "done", "data": {"turn": state.turn, "tool_calls": tool_calls_made, "step_limit": True}}
    except TwiggyError as e:
        outcome_word = f"failed ({e.code})"
        yield {"event": "error", "data": {"error": e.code, "message": e.message}}
    except Exception:
        outcome_word = "failed (agent_error)"
        yield {"event": "error", "data": {"error": "agent_error", "message": "Something went wrong. Please try again."}}
    finally:
        timer.finish(outcome_word)
        timing.activate(None)
        _repair(conv)
