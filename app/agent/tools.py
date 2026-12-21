"""How Genie calls tools: in-process, through the SAME MCP server object that serves /mcp, so the agent and an outside
MCP client run literally the same 11 tools with the same validation and the same safety rules.

Two things differ on purpose:
  * place_order is shown to the model with NO arguments. The confirmation id and flags are filled in by gate.py.
  * the model never sees confirmation ids at all (they are replaced in the text it reads).
Plus one agent-only tool, get_usual_order, for "my usual" (history only, never orders anything)."""
import json
from dataclasses import dataclass
from typing import Any

import anyio

from .. import core, db, mcp_server
from ..errors import TwiggyError

MAX_RESULT_CHARS = 12000
HIDDEN = "(held by the system)"

USUAL_TOOL = {
    "type": "function",
    "function": {
        "name": "get_usual_order",
        "description": "What this user has ordered before: their most repeated orders and favourite dishes. Use for "
                       "'my usual' or 'same as last time'. History only: nothing is added or ordered. If the user "
                       "wants it, add the items with add_to_cart (safety rules apply again) and ask before ordering.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
}
PLACE_ORDER_DESCRIPTION = ("Place the order the user just approved. Takes no arguments: the system supplies the "
                           "confirmation. It is refused unless the user said a clear yes in a message AFTER the preview "
                           "was shown. Never call it in the same turn as preview_order.")


@dataclass
class Outcome:
    ok: bool
    text: str                      # what the model reads
    data: dict | None = None       # structured result, for events and the gate
    error_code: str = ""


def _cap(text: str) -> str:
    if len(text) <= MAX_RESULT_CHARS:
        return text
    return text[:MAX_RESULT_CHARS] + '... [shortened: ask for something narrower]'


class ToolBridge:
    def __init__(self):
        self.server = mcp_server.build_server()
        self._specs: list[dict] | None = None
        self._names: set[str] = set()

    async def specs(self) -> list[dict]:
        if self._specs is None:
            specs = []
            for t in await self.server.list_tools():
                schema = json.loads(json.dumps(t.input_schema))
                description = t.description or ""
                if t.name == "place_order":
                    schema = {"type": "object", "properties": {}, "additionalProperties": False}
                    description = PLACE_ORDER_DESCRIPTION
                schema.pop("title", None)
                specs.append({"type": "function", "function": {"name": t.name, "description": description,
                                                                "parameters": schema}})
            specs.append(USUAL_TOOL)
            self._specs = specs
            self._names = {s["function"]["name"] for s in specs}
        return self._specs

    async def call(self, name: str, arguments: dict, user_id: int) -> Outcome:
        await self.specs()
        if name not in self._names:
            return self._fail("UNKNOWN_TOOL", f"There is no tool called {name!r}.")
        if name == "get_usual_order":
            return await self._usual(user_id)
        token = mcp_server.current_user_id.set(user_id)
        try:
            result = await self.server.call_tool(name, arguments)
        except Exception as e:      # the SDK raises for invalid arguments; the model should be able to read and fix it
            return self._fail("INVALID_ARGUMENTS", _first_line(str(e)))
        finally:
            mcp_server.current_user_id.reset(token)
        text = "".join(getattr(c, "text", "") for c in result.content)
        if result.is_error:
            code = text.split(":", 1)[0].strip() if ":" in text else "TOOL_ERROR"
            return Outcome(False, _cap(text), None, code)
        data = result.structured_content if isinstance(result.structured_content, dict) else _try_json(text)
        if name == "preview_order" and isinstance(data, dict):
            shown = {**data, "confirmation_id": HIDDEN}
            return Outcome(True, _cap(json.dumps(shown, ensure_ascii=False)), data)
        return Outcome(True, _cap(json.dumps(data, ensure_ascii=False) if data is not None else text), data)

    async def _usual(self, user_id: int) -> Outcome:
        def job():
            conn = db.connect()
            try:
                return core.usual_orders(conn, user_id)
            finally:
                conn.close()
        try:
            data = await anyio.to_thread.run_sync(job)
        except TwiggyError as e:
            return self._fail(e.code.upper(), e.message)
        return Outcome(True, _cap(json.dumps(data, ensure_ascii=False)), data)

    @staticmethod
    def _fail(code: str, message: str) -> Outcome:
        return Outcome(False, f"{code}: {message}", None, code)


def _first_line(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return "Invalid arguments: " + " ".join(lines[:3])[:300]


def _try_json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def public_data(name: str, data: dict | None) -> dict | None:
    """Result data safe to send to the browser: the confirmation id stays on the server."""
    if data is None:
        return None
    if name == "preview_order":
        return {k: v for k, v in data.items() if k != "confirmation_id"}
    return data
