r"""Measure what we send to the model on each call: the system prompt, the tool definitions, and typical tool results.

    .\.venv\Scripts\python scripts\measure_tokens.py                 # local estimate only (no network)
    .\.venv\Scripts\python scripts\measure_tokens.py --exact         # also ask the real model for usage.prompt_tokens
    .\.venv\Scripts\python scripts\measure_tokens.py --exact --save before.json

The estimate is characters / 4.2, calibrated against the provider's exact count of our own JSON tool definitions. The exact numbers come
from one tiny call per row (max_tokens 8) and are the provider's own count for your model. Keys are never printed.
Uses a temporary database and a throwaway user; nothing is ordered for real."""
import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["TWIGGY_DB"] = os.path.join(tempfile.mkdtemp(), "measure.db")
os.environ["TWIGGY_DEMO_USERS"] = "0"


def est(text: str) -> int:
    return round(len(text) / 4.2)      # 4.2 chars/token: calibrated on the provider's exact count of our tool definitions


async def build_rows():
    from app import catalog, core, db
    from app.agent import loop as loop_mod
    from app.agent.prompt import system_prompt
    from app.agent.tools import ToolBridge

    conn = db.connect()
    db.init_db(conn)
    catalog.load_catalog(conn)
    uid = core.create_user(conn, "measure@example.com", "x")
    core.set_profile(conn, uid, diet="veg", allergens=["peanut"], city="Bengaluru", budget=400, address="12 MG Road, Bengaluru")
    conn.close()

    bridge = ToolBridge()
    specs = await bridge.specs()
    system = {"role": "system", "content": system_prompt({"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 400})}

    async def run(name, args, hint=""):
        try:
            out = await bridge.call(name, args, uid, hint=hint)       # newer signature
        except TypeError:
            out = await bridge.call(name, args, uid)
        return out

    results = {}
    results["search_restaurants('veg noodles', max_price 300), default limit"] = await run("search_restaurants", {"query": "veg noodles", "max_price": 300}, "veg noodles")
    results["search_restaurants('biryani') with no match in the city"] = await run("search_restaurants", {"query": "veg biryani"}, "veg biryani")
    results["get_menu(R019), a full menu"] = await run("get_menu", {"restaurant_id": "R019"}, "veg noodles")
    results["add_to_cart -> cart view"] = await run("add_to_cart", {"dish_id": "D0457", "quantity": 2})
    prev = await run("preview_order", {})
    results["preview_order"] = prev
    conf = (prev.data or {}).get("confirmation_id", "")
    placed = await run("place_order", {"confirmation_id": conf, "user_confirmed": True})
    results["place_order -> order"] = placed
    oid = (placed.data or {}).get("order_id", "")
    results["track_order"] = await run("track_order", {"order_id": oid})
    return system, specs, results, uid, bridge, loop_mod


def tool_msgs(call_id, name, args, text):
    return [{"role": "assistant", "content": None, "tool_calls": [{"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]},
            {"role": "tool", "tool_call_id": call_id, "content": text}]


def conversation(results, loop_mod):
    """A realistic 3-turn history ending with the user's 'add one', with and without older results compressed."""
    s = results["search_restaurants('veg noodles', max_price 300), default limit"].text
    m = results["get_menu(R019), a full menu"].text
    msgs = [{"role": "user", "content": "veg noodles under 300"}] + tool_msgs("c1", "search_restaurants", {"query": "veg noodles", "max_price": 300}, s)
    msgs += [{"role": "assistant", "content": "Royal Co 19 has Veg Hakka Noodles (Regular) for ₹286, and Urban Point 115 has Veg Manchurian (Large) for ₹272."},
             {"role": "user", "content": "show me the Royal Co 19 menu"}] + tool_msgs("c2", "get_menu", {"restaurant_id": "R019"}, m)
    msgs += [{"role": "assistant", "content": "Here is the menu. Want any of these?"}, {"role": "user", "content": "add one"}]
    return msgs


async def exact(base_url, key, model, messages, tools, effort):
    import httpx
    body = {"model": model, "messages": messages, "max_tokens": 8, "temperature": 0}
    if tools:
        body["tools"] = tools
    if effort:
        body["reasoning_effort"] = effort
    url = (base_url or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
    for attempt in range(4):
        try:
            async with httpx.AsyncClient(timeout=120) as c:
                r = await c.post(url, json=body, headers={"Authorization": "Bearer " + key})
        except httpx.HTTPError as e:
            if attempt < 3:
                await asyncio.sleep(10)
                continue
            return f"error {type(e).__name__}"
        if r.status_code == 200:
            return r.json().get("usage", {}).get("prompt_tokens")
        if r.status_code in (429, 408, 500, 502, 503) and attempt < 3:
            await asyncio.sleep(15 * (attempt + 1))
            continue
        return f"HTTP {r.status_code}"
    return None


async def main(a):
    from app import config
    system, specs, results, uid, bridge, loop_mod = await build_rows()
    msgs_plain = conversation(results, loop_mod)
    compact = getattr(loop_mod, "compact_history", None)
    msgs_compact = None
    if compact:
        msgs_compact = json.loads(json.dumps(msgs_plain))
        compact(msgs_compact)

    rows = []   # (label, text-or-messages, kind)
    rows.append(("system prompt", system["content"], [system], None))
    rows.append(("tool definitions (12 tools)", json.dumps(specs, ensure_ascii=False), [], specs))
    rows.append(("system prompt + tool definitions (fixed cost of EVERY model call)", None, [system], specs))
    for label, out in results.items():
        rows.append((f"tool result: {label}", out.text, None, None))
    rows.append(("history after 3 turns, older results as sent before (uncompressed)", None, [system] + msgs_plain, specs))
    if msgs_compact:
        rows.append(("history after 3 turns, older results compressed", None, [system] + msgs_compact, specs))

    key, model, base = config.LLM_API_KEY, config.LLM_MODEL, config.LLM_BASE_URL
    use_exact = a.exact and key and model
    if a.exact and not use_exact:
        print("(--exact skipped: LLM_API_KEY / LLM_MODEL are not set)")
    out_rows = []
    print(f"{'what':<78}{'chars':>8}{'est.tokens':>12}{'exact':>9}")
    for label, text, msgs, tools in rows:
        if text is None and msgs is not None:
            text = json.dumps(msgs, ensure_ascii=False) + (json.dumps(tools, ensure_ascii=False) if tools else "")
        chars = len(text)
        ex = ""
        if use_exact and msgs is not None:
            probe = msgs if any(m["role"] == "user" for m in msgs) else msgs + [{"role": "user", "content": "hi"}]
            ex = await exact(base, key, model, probe, tools, config.__dict__.get("LLM_REASONING_EFFORT", ""))
            time.sleep(a.pause)
        out_rows.append({"what": label, "chars": chars, "estimate": est(text), "exact": ex if ex != "" else None})
        print(f"{label[:77]:<78}{chars:>8}{est(text):>12}{str(ex):>9}")
    if use_exact:
        print("exact = the provider's prompt_tokens for that request (rows that are bare tool results are not requests, so blank)")
    if a.save:
        Path(a.save).write_text(json.dumps(out_rows, indent=1, ensure_ascii=False), encoding="utf-8")
        print("saved", a.save)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--exact", action="store_true", help="ask the real model for its own token count (a few tiny calls)")
    ap.add_argument("--pause", type=float, default=12.0, help="seconds between exact calls (provider per-minute limits)")
    ap.add_argument("--save")
    for stream in (sys.stdout,):
        stream.reconfigure(encoding="utf-8", errors="replace")
    asyncio.run(main(ap.parse_args()))
