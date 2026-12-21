"""The gate is pure code: test it directly, with no model and no database."""
import pytest

from app import config
from app.agent.gate import GateState, check_place_order, is_clear_yes, record_result

CLEAR = ["yes", "Yes", "YES!", "yes please", "Yeah", "yep", "go ahead", "Go ahead!", "place it", "place the order",
         "yes, place it", "confirm", "Confirmed.", "do it", "order it", "yes go ahead and place my order", "haan",
         "absolutely", "sure, place it", "ok go ahead", "proceed", "yes thanks"]
NOT_CLEAR = ["", "   ", "ok", "okay", "sure", "hmm", "yes?", "yes but make it spicy", "yes, but without onions",
             "no", "no thanks", "don't", "don't place it", "yes no", "wait", "not yet", "yes later", "maybe yes",
             "add a coke", "what's the total?", "can you place it?", "cancel", "change the dish",
             "yes, and also add a dessert", "if it is under 500 then yes", "👍", "yes 👍", "y3s",
             "yes " * 10, "I think so", "sounds good", "looks good", "fine", "yes, please send it to my friend instead"]


@pytest.mark.parametrize("text", CLEAR)
def test_clear_yes(text):
    assert is_clear_yes(text), text


@pytest.mark.parametrize("text", NOT_CLEAR)
def test_not_clear_yes(text):
    assert not is_clear_yes(text), text


def test_non_strings_are_not_yes():
    assert not is_clear_yes(None) and not is_clear_yes(["yes"]) and not is_clear_yes(1)


def state_with_preview(total=300, preview_turn=1, turn=2):
    s = GateState(turn=preview_turn)
    record_result(s, "preview_order", True, {"confirmation_id": "cf_real", "total": total})
    s.turn = turn
    return s


def test_no_preview_means_blocked():
    d = check_place_order(GateState(turn=1), "yes")
    assert not d.allowed and d.code == "NO_PREVIEW"


def test_preview_in_the_same_turn_is_blocked_even_with_yes():
    s = GateState(turn=1)
    record_result(s, "preview_order", True, {"confirmation_id": "cf_real", "total": 300})
    d = check_place_order(s, "yes")
    assert not d.allowed and d.code == "NEEDS_USER_CONFIRMATION"


def test_earlier_preview_plus_clear_yes_passes_and_uses_the_recorded_id():
    d = check_place_order(state_with_preview(), "yes please")
    assert d.allowed and d.arguments == {"confirmation_id": "cf_real"}


def test_earlier_preview_but_unclear_message_is_blocked():
    for text in ("ok", "yes but make it spicy", "what is the total?", "no"):
        assert not check_place_order(state_with_preview(), text).allowed


def test_changing_the_cart_voids_the_preview():
    s = state_with_preview()
    record_result(s, "add_to_cart", True, {"item_count": 2})
    assert check_place_order(s, "yes").code == "NO_PREVIEW"


def test_a_failed_cart_change_keeps_the_preview():
    s = state_with_preview()
    record_result(s, "add_to_cart", False, None, "ALLERGEN_CONFLICT")
    assert check_place_order(s, "yes").allowed


def test_new_preview_replaces_the_old_one_and_needs_a_new_turn():
    s = state_with_preview()
    record_result(s, "preview_order", True, {"confirmation_id": "cf_new", "total": 300})   # made in turn 2
    d = check_place_order(s, "yes")
    assert not d.allowed and d.code == "NEEDS_USER_CONFIRMATION"
    s.turn = 3
    assert check_place_order(s, "yes").arguments["confirmation_id"] == "cf_new"


def test_placed_order_clears_the_preview_so_it_cannot_be_reused():
    s = state_with_preview()
    record_result(s, "place_order", True, {"order_id": "TW1"})
    assert check_place_order(s, "yes").code == "NO_PREVIEW"


def test_expired_or_used_confirmation_is_forgotten():
    for code in ("CONFIRMATION_EXPIRED", "CONFIRMATION_USED", "CART_CHANGED", "CONFIRMATION_SUPERSEDED"):
        s = state_with_preview()
        record_result(s, "place_order", False, None, code)
        assert check_place_order(s, "yes").code == "NO_PREVIEW", code


def test_high_value_needs_a_second_yes_in_a_later_turn():
    big = config.HIGH_VALUE_LIMIT + 1
    s = state_with_preview(total=big)
    first = check_place_order(s, "yes")                        # turn 2: no ack yet
    assert first.allowed and "high_value_ack" not in first.arguments
    record_result(s, "place_order", False, None, "HIGH_VALUE_ACK_REQUIRED")
    again_same_turn = check_place_order(s, "yes")              # the model retries in the SAME turn: still no ack
    assert again_same_turn.allowed and "high_value_ack" not in again_same_turn.arguments
    s.turn = 3                                                 # the user answers the big-amount question
    assert check_place_order(s, "yes").arguments == {"confirmation_id": "cf_real", "high_value_ack": True}
    assert not check_place_order(s, "yes but cheaper").allowed


def test_a_new_preview_restarts_the_high_value_question():
    s = state_with_preview(total=config.HIGH_VALUE_LIMIT + 1)
    record_result(s, "place_order", False, None, "HIGH_VALUE_ACK_REQUIRED")
    s.turn = 3
    record_result(s, "preview_order", True, {"confirmation_id": "cf_two", "total": config.HIGH_VALUE_LIMIT + 1})
    s.turn = 4
    assert "high_value_ack" not in check_place_order(s, "yes").arguments
