"""Run the real app with a scripted stand-in for the chat model, to try the web UI with no LLM key.

    .venv/Scripts/python scripts/dev_fake_server.py            # http://127.0.0.1:8765, demo clock 60x
    try: "noodles", "wrong price", "veg biryani", "preview", then click Yes

Not used in production. The tools, guardrails, gate and database are all the real ones.
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("TWIGGY_DB", os.path.join(tempfile.mkdtemp(), "dev.db"))
os.environ.setdefault("SIM_SPEED", os.environ.get("SIM_SPEED", "120"))

import uvicorn  # noqa: E402

from app import chat  # noqa: E402
from app.agent.llm import Final, TextDelta, ToolCall  # noqa: E402
from app.main import app  # noqa: E402


class ScriptedLLM:
    async def stream(self, messages, tools):
        last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
        text = messages[last_user]["content"].lower()
        done = [m for m in messages[last_user + 1:] if m["role"] == "tool"]
        step = len(done)

        def tool(name, **a):
            return Final(tool_calls=[ToolCall(f"c{last_user}_{step}", name, json.dumps(a))])

        if "noodles" in text or "wrong price" in text:
            if step == 0:
                reply = tool("search_restaurants", query="veg noodles", city="Bengaluru", max_price=300)
            elif "wrong" in text:
                reply = Final(content="Royal Co 19 has **Veg Manchurian (Large)** for ₹999 and noodles for ₹286.")
            else:
                reply = Final(content="Here are some veg noodle spots:\n\n| Dish | Where |\n|---|---|\n"
                                      "| Veg Hakka Noodles | **Royal Co 19** |\n| Veg Manchurian | Urban Point 115 |\n\n"
                                      "Tap **Add +** on a card to put it in your cart.")
        elif "biryani" in text:
            reply = tool("search_restaurants", query="veg biryani", city="Bengaluru", max_price=500) if step == 0 else Final(
                content="There's no veg biryani in Bengaluru right now. Biryani is available in Hyderabad and Chennai, "
                        "just so you know.")
        elif "menu" in text:
            reply = tool("get_menu", restaurant_id="R019") if step == 0 else Final(content="Here is the Royal Co 19 menu.")
        elif "preview" in text or "order it" in text:
            if step == 0:
                reply = tool("add_to_cart", dish_id="D0457", quantity=2)
            elif step == 1:
                reply = tool("preview_order")
            else:
                reply = Final(content="Here's your order. Shall I place it?")
        elif text.strip().startswith("yes"):
            reply = tool("place_order") if step == 0 else Final(content="Your order is placed! You can follow it live.")
        else:
            reply = Final(content="I can find **noodles**, show a **menu**, or **preview** an order. Try one!")

        if reply.content:
            words = reply.content.split(" ")
            for i, w in enumerate(words):
                yield TextDelta(w + (" " if i < len(words) - 1 else ""))
        yield reply


app.dependency_overrides[chat.get_llm] = lambda: ScriptedLLM()

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8765")), log_level="warning")
