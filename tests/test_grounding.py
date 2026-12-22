"""Price grounding: every rupee amount in a Genie reply must come from that turn's tool results."""
from app.agent.evals import amounts_in_text, check_price_grounding, check_turn
from tests.fake_llm import FakeLLM, call, say
from tests.test_agent import Chat, conn, new_user, world  # noqa: F401  (fixtures)


def test_amount_parsing():
    assert amounts_in_text("₹286, Rs. 1,286 and 50 rupees, INR 99; 3 x dosa") == [286, 1286, 50, 99]


def test_grounded_and_ungrounded_replies():
    tools = ['{"name": "Veg Hakka Noodles (Regular)", "price": 341}']
    assert check_price_grounding("Veg Hakka Noodles (Regular) is ₹341.", tools) == []
    bad = check_price_grounding("Veg Hakka Noodles (Regular) is ₹286.", tools)
    assert [b["amount"] for b in bad] == [286.0] and "Hakka" in bad[0]["context"]
    assert check_price_grounding("No prices here.", tools) == []
    assert check_price_grounding("That is ₹341 and ₹10", tools)[0]["amount"] == 10.0   # one real, one not


def _dragon_hub_turn(conn, reply):
    chat = Chat(new_user(conn, diet="veg"))
    before = len(chat.conv.messages)
    chat.say("noodles from Dragon Hub 67", FakeLLM(call("get_menu", restaurant_id="R067"), say(reply)))
    return check_turn(chat.conv.messages, before)


def test_dragon_hub_real_price_is_341_and_a_reply_saying_286_is_flagged(conn):
    bad = _dragon_hub_turn(conn, "Dragon Hub 67 has Veg Hakka Noodles (Regular) for ₹286.")
    assert [b["amount"] for b in bad] == [286.0]


def test_dragon_hub_correct_price_passes(conn):
    assert _dragon_hub_turn(conn, "Dragon Hub 67 has Veg Hakka Noodles (Regular) for ₹341.") == []


def test_a_price_from_an_earlier_turn_does_not_count(conn):
    chat = Chat(new_user(conn, diet="veg"))
    chat.say("menu", FakeLLM(call("get_menu", restaurant_id="R067"), say("Hakka Noodles is ₹341.")))
    before = len(chat.conv.messages)
    chat.say("price again?", FakeLLM(say("It is ₹341.")))          # no tool call this turn
    assert [b["amount"] for b in check_turn(chat.conv.messages, before)] == [341.0]


def test_digits_in_ids_and_names_do_not_excuse_a_wrong_price():
    tools = ['{"id": "D0286", "name": "Dragon Hub 286", "price": 341, "rating": 4.2}']
    assert [b["amount"] for b in check_price_grounding("It costs ₹286.", tools)] == [286.0]
    assert check_price_grounding("It costs ₹341.", tools) == []
    assert check_price_grounding("Total is ₹858", ['{"warnings": ["Total ₹858 is over your budget"]}']) == []
