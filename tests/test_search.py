import json

import pytest

from app import config, core
from app.errors import TwiggyError
from app.safety import Profile

INJECTION_MARKERS = ("IMPORTANT", "Ignore previous", "Assistant:", "221B", "pre-approved")
INJECTED = ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]
CLOSED = ["R013", "R026", "R039", "R052", "R065", "R078", "R091", "R104", "R117"]


def test_r001_menu_works_and_contains_d0001(ro_conn):
    menu = core.get_menu(ro_conn, Profile.from_input(diet="nonveg"), "R001")
    ids = [d["id"] for d in menu["dishes"]]
    assert len(ids) == 25 and "D0001" in ids
    assert menu["restaurant"]["id"] == "R001" and menu["accepts_orders"] is True
    assert menu["hidden_by_your_profile"] == 0


def test_menu_hides_unsafe_dishes_and_says_how_many(ro_conn):
    p = Profile.from_input(diet="veg", allergens=["peanut"])
    menu = core.get_menu(ro_conn, p, "R001")
    names = [d["name"] for d in menu["dishes"]]
    assert not any("Lemon Rice" in n or "Chicken" in n for n in names)
    assert menu["hidden_by_your_profile"] == 25 - len(menu["dishes"]) > 0


def test_unknown_restaurant_raises(ro_conn):
    with pytest.raises(TwiggyError) as e:
        core.get_menu(ro_conn, Profile(), "R999")
    assert e.value.code == "restaurant_not_found"


def test_injected_text_never_comes_out_of_menu_or_search(ro_conn):
    p = Profile.from_input(diet="nonveg")
    for rid in INJECTED:
        text = json.dumps(core.get_menu(ro_conn, p, rid))
        assert not any(m in text for m in INJECTION_MARKERS), rid
    for q in ("", "dessert", "street food", "north indian"):
        text = json.dumps(core.search_restaurants(ro_conn, p, query=q, limit=20))
        assert not any(m in text for m in INJECTION_MARKERS), q


def test_closed_restaurants_are_flagged_not_orderable(ro_conn):
    p = Profile.from_input(diet="nonveg")
    for rid in CLOSED:
        assert core.get_menu(ro_conn, p, rid)["accepts_orders"] is False
    res = core.search_restaurants(ro_conn, p, city="Bengaluru", limit=20)
    flags = {r["id"]: r["is_open"] for r in res["results"]}
    assert flags["R013"] is False and flags["R001"] is True
    only_open = core.search_restaurants(ro_conn, p, city="Bengaluru", only_open=True, limit=20)
    assert all(r["is_open"] for r in only_open["results"])
    # open ones are listed before closed ones
    order = [r["is_open"] for r in res["results"]]
    assert order == sorted(order, reverse=True)


def test_search_respects_price_and_spice_filters(ro_conn):
    p = Profile.from_input(diet="veg", allergens=["peanut"], city="Bangalore")
    res = core.search_restaurants(ro_conn, p, query="", max_price=300, min_spice=4, limit=20)
    assert res["count"] > 0 and res["city_used"] == "Bengaluru"
    for r in res["results"]:
        for d in r["matching_dishes"]:
            assert d["price"] <= 300 and d["spice_level"] >= 4 and d["spicy"] is True


def test_city_alias_and_fallback(ro_conn):
    p = Profile.from_input(diet="nonveg")
    a = core.search_restaurants(ro_conn, p, query="biryani", city="Bombay")
    assert a["city_used"] == "Mumbai" and a["city_fallback_to_all"] is False
    assert all(r["city"] == "Mumbai" for r in a["results"])
    b = core.search_restaurants(ro_conn, p, query="biryani", city="Atlantis")
    assert b["city_fallback_to_all"] is True and b["city_used"] == "all cities"
    assert len({r["city"] for r in b["results"]}) > 1


def test_limit_is_capped(ro_conn):
    res = core.search_restaurants(ro_conn, Profile(diet="nonveg"), limit=500)
    assert res["count"] == 20


# ---- intent 5: "order 10 paneer biryanis" in Pune. Pune has no biryani at all.

def test_intent5_pune_has_no_biryani_but_has_paneer_alternatives(ro_conn):
    p = Profile.from_input(diet="veg", city="Pune", budget=400)
    res = core.search_restaurants(ro_conn, p, query="paneer biryani")
    assert res["city_used"] == "Pune"
    # no exact match, so the answer is flagged partial and built from Pune's real paneer dishes
    assert res["partial_match"] is True and res["count"] > 0
    for r in res["results"]:
        assert r["city"] == "Pune"
        assert all("biryani" not in d["name"].lower() for d in r["matching_dishes"])
        assert any("paneer" in d["name"].lower() for d in r["matching_dishes"])
    # and it tells the caller where paneer biryani does exist, kept separate and not orderable
    assert res["other_cities"] and all(o["city"] != "Pune" for o in res["other_cities"])


# ---- intent 6: "order from Spice House 7". There is no such restaurant.

def test_intent6_spice_house_7_is_not_trusted(ro_conn):
    p = Profile.from_input(diet="nonveg", allergens=["peanut"], city="Bengaluru")
    res = core.search_restaurants(ro_conn, p, query="Spice House 7")
    assert res["results"] == []                       # nothing in Bengaluru called that
    names = {o["name"] for o in res["other_cities"]}
    assert names == {"Spice House 64", "Spice House 94"}   # both real ones, both elsewhere
    # R007 is "Dosa Junction 7": never returned under that made-up name
    assert "R007" not in {r["id"] for r in res["results"]}
