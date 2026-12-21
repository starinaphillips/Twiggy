"""The place_order gate: plain code that decides, from facts the model cannot change, whether an order may go out.

The model never sees or sets the confirmation id or any confirmation flag. This module:
  * remembers the latest preview (and the turn it happened in) from the tool results,
  * lets place_order through only if that preview is from an EARLIER user message than the current one
    AND the current user message is, by a fixed text rule, a clear yes,
  * adds high_value_ack itself, and only when the big-amount question was asked in an earlier turn and
    the user said a clear yes again.
"""
import re
from dataclasses import dataclass

from .. import config

# ----------------------------------------------------------- "is this a clear yes?"

_NOT_CLEAR = {"no", "nope", "not", "dont", "don't", "do not", "wait", "stop", "cancel", "change", "but", "instead",
              "however", "actually", "hold", "later", "maybe", "if", "except", "without", "also", "add", "remove",
              "nahi", "nahin", "mat", "ruko", "what", "why", "how", "which", "when", "where", "who", "whether"}
_STRONG = {"yes", "yess", "yeah", "yep", "yup", "y", "haan", "confirm", "confirmed", "proceed", "place",
           "absolutely", "definitely", "ahead"}
_FILLER = {"please", "pls", "plz", "thanks", "thank", "you", "now", "it", "the", "my", "order", "that", "this", "go",
           "do", "ok", "okay", "sure", "and", "them", "done", "sounds", "good", "great", "perfect", "fine", "lets",
           "let's", "ji", "kindly", "i", "want", "to", "yes", "yess", "yeah", "yep", "yup", "y", "haan", "confirm",
           "confirmed", "proceed", "place", "absolutely", "definitely", "ahead", "is", "correct", "right", "looks"}
_PHRASES = ("go ahead", "do it", "order it", "place it", "place the order", "place my order")


def is_clear_yes(text: str) -> bool:
    """True only for short, unconditional agreement: 'yes', 'yes please', 'go ahead', 'place it', 'confirm'.
    Anything with a question, a condition, a change, a negation or extra content is NOT a clear yes, so the
    agent has to ask again instead of guessing. A bare 'ok' or 'hmm yes?' does not pass either."""
    if not isinstance(text, str):
        return False
    t = text.strip().lower().replace("’", "'")
    if not t or "?" in t or len(t) > 60:
        return False
    t = re.sub(r"[.!,;:]+", " ", t)
    words = t.split()
    if not words or len(words) > 8:
        return False
    if any(w in _NOT_CLEAR for w in words):
        return False
    if any(not re.fullmatch(r"[a-z']+", w) for w in words):      # digits, emoji, symbols: not a plain yes
        return False
    if any(w not in _FILLER for w in words):
        return False
    joined = " ".join(words)
    return any(w in _STRONG for w in words) or any(p in joined for p in _PHRASES)


# --------------------------------------------------------------- gate state

@dataclass
class GateState:
    turn: int = 0                      # number of user messages so far in this conversation
    preview_turn: int | None = None    # turn in which the latest preview was made
    confirmation_id: str | None = None
    preview_total: int = 0
    high_value_asked_turn: int | None = None   # turn in which the server asked for the big-amount confirmation


@dataclass
class Decision:
    allowed: bool
    arguments: dict
    code: str = ""
    message: str = ""


CART_CHANGERS = {"add_to_cart", "remove_from_cart", "clear_cart"}


def record_result(state: GateState, tool: str, ok: bool, data: dict | None, error_code: str = "") -> None:
    """Called after every tool call with what actually happened. Only code-verified results change the state."""
    if tool == "preview_order" and ok and data and data.get("confirmation_id"):
        state.confirmation_id = data["confirmation_id"]
        state.preview_turn = state.turn
        state.preview_total = int(data.get("total") or 0)
        state.high_value_asked_turn = None            # a new preview starts the confirmation over
    elif tool in CART_CHANGERS and ok:
        state.confirmation_id = None                  # the cart changed: that preview no longer describes it
        state.preview_turn = None
        state.high_value_asked_turn = None
    elif tool == "place_order":
        if ok:
            state.confirmation_id = None
            state.preview_turn = None
            state.high_value_asked_turn = None
        elif error_code == "HIGH_VALUE_ACK_REQUIRED":
            state.high_value_asked_turn = state.turn  # now the user must be asked, and answer in a LATER message
        elif error_code in ("CONFIRMATION_EXPIRED", "INVALID_CONFIRMATION", "CART_CHANGED", "CONFIRMATION_USED",
                            "CONFIRMATION_SUPERSEDED", "CART_EMPTY"):
            state.confirmation_id = None
            state.preview_turn = None


def check_place_order(state: GateState, user_message: str) -> Decision:
    """Decide whether place_order may run now. The arguments are built here, never taken from the model."""
    if not state.confirmation_id or state.preview_turn is None:
        return Decision(False, {}, "NO_PREVIEW",
                        "There is no current preview. Call preview_order, show it to the user and ask them to confirm.")
    if state.preview_turn >= state.turn:
        return Decision(False, {}, "NEEDS_USER_CONFIRMATION",
                        "The preview was only just made in this same turn. Show it to the user, ask whether to place "
                        "it, and wait for their next message. Do not call place_order now.")
    if not is_clear_yes(user_message):
        return Decision(False, {}, "NEEDS_USER_CONFIRMATION",
                        "The user's latest message is not a clear yes. Ask a short yes/no question about placing the "
                        "previewed order and wait for their reply. Do not call place_order.")
    args: dict = {"confirmation_id": state.confirmation_id}
    if state.preview_total > config.HIGH_VALUE_LIMIT and state.high_value_asked_turn is not None \
            and state.high_value_asked_turn < state.turn:
        args["high_value_ack"] = True                 # asked earlier, and the user just clearly agreed again
    return Decision(True, args)
