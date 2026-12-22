"""Checks run over a finished Genie turn. Not used while serving: tests, scripts/chat_smoke.py and offline evals.

Price grounding: every rupee amount in the reply must appear in that turn's tool results. A model that states a price
it did not get from a tool (from memory, or by mixing up two dishes) is reported, with the amounts that were real.
"""
import json
import re

# ₹286, Rs 286, Rs. 1,286, INR 286, 286 rupees. Amounts after "x" / "×" (quantities) are not prices.
_AMOUNT = re.compile(r"(?:₹|rs\.?|inr)\s*(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s*(?:rupees?|rs\b)", re.I)


def _num(text: str) -> float:
    return float(text.replace(",", ""))


def amounts_in_text(text: str) -> list[float]:
    return [_num(a or b) for a, b in _AMOUNT.findall(text or "")]


# Only money-like fields count. Digits in ids and names ("D0286", "Dragon Hub 67") are not prices, so a model that
# says "₹286" cannot be excused by a dish id that happens to contain 286.
_MONEY_KEY = re.compile(r"price|total|amount|remaining|limit|budget|cost", re.I)


def _numbers_in(value, out: set, key: str = "") -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        if _MONEY_KEY.search(key):
            out.add(float(value))
    elif isinstance(value, str):
        out.update(amounts_in_text(value))
    elif isinstance(value, dict):
        for k, v in value.items():
            _numbers_in(v, out, str(k))
    elif isinstance(value, (list, tuple)):
        for v in value:
            _numbers_in(v, out, key)


def tool_result_numbers(tool_texts: list[str]) -> set:
    """Every number that appears anywhere in the turn's tool results (JSON or plain text)."""
    out: set = set()
    for t in tool_texts:
        try:
            _numbers_in(json.loads(t), out)
        except (ValueError, TypeError):
            out.update(amounts_in_text(t))
    return out


def check_price_grounding(reply: str, tool_texts: list[str]) -> list[dict]:
    """Mismatches: [{"amount": 286.0, "context": "...Veg Hakka Noodles (Regular) is ₹286"}]. Empty means grounded."""
    allowed = tool_result_numbers(tool_texts)
    bad = []
    for m in _AMOUNT.finditer(reply or ""):
        amount = _num(m.group(1) or m.group(2))
        if amount not in allowed:
            lo, hi = max(0, m.start() - 50), min(len(reply), m.end() + 10)
            bad.append({"amount": amount, "context": reply[lo:hi].strip()})
    return bad


def turn_texts(messages: list[dict], since: int) -> tuple[str, list[str]]:
    """From a Conversation's messages and the index where the turn began: (final reply, this turn's tool results)."""
    turn = messages[since:]
    tools = [m["content"] for m in turn if m["role"] == "tool"]
    replies = [m["content"] for m in turn if m["role"] == "assistant" and m.get("content") and not m.get("tool_calls")]
    return (replies[-1] if replies else ""), tools


def check_turn(messages: list[dict], since: int) -> list[dict]:
    reply, tools = turn_texts(messages, since)
    return check_price_grounding(reply, tools)
