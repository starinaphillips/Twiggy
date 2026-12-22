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

def test_intent5_pune_has_no_biryani_says_so_and_lists_other_cities_separately(ro_conn):
    p = Profile.from_input(diet="veg", city="Pune", budget=400)
    res = core.search_restaurants(ro_conn, p, query="paneer biryani")
    assert res["city_used"] == "Pune"
    # nothing in Pune matches every word: no results at all (no look-alike dishes), flagged plainly
    assert res["no_exact_match"] is True and res["count"] == 0 and res["results"] == []
    # where paneer biryani does exist is kept separate and not orderable from Pune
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


# ---- diet words are filters; exact dish-name matches first; no look-alike filler

def _veg_blr(ro_conn, q, **kw):
    return core.search_restaurants(ro_conn, Profile.from_input(diet="nonveg", city="Bengaluru"), q,
                                   city="Bengaluru", **kw)


def test_veg_biryani_in_bengaluru_says_no_exact_match_and_does_not_pad_with_veg_dishes(ro_conn):
    # the data has no biryani of any kind in Bengaluru (Biryani Express 31 sells desserts)
    res = core.search_restaurants(ro_conn, Profile.from_input(diet="veg", city="Bengaluru"), "veg biryani",
                                  city="Bengaluru", max_price=500)
    assert res["diet_filters"] == ["veg"]
    assert res["no_exact_match"] is True and res["results"] == []
    assert res["other_cities"] and all(o["city"] != "Bengaluru" for o in res["other_cities"])


def test_diet_word_is_a_filter_not_a_scored_word(ro_conn):
    res = _veg_blr(ro_conn, "veg noodles", limit=20)
    assert res["no_exact_match"] is False and res["count"] > 0
    assert res["diet_filters"] == ["veg"]
    for r in res["results"]:
        assert r["matching_dishes"] and all(d["veg_type"] == "veg" for d in r["matching_dishes"])
    # "non-veg" in any spelling filters the other way
    for q in ("nonveg biryani", "non-veg biryani", "non veg biryani"):
        res = core.search_restaurants(ro_conn, Profile.from_input(diet="nonveg"), q, city="Hyderabad", limit=20)
        assert res["diet_filters"] == ["nonveg"] and res["count"] > 0
        assert all(d["veg_type"] == "nonveg" for r in res["results"] for d in r["matching_dishes"])


def test_jain_and_egg_filters(ro_conn):
    res = core.search_restaurants(ro_conn, Profile.from_input(diet="nonveg"), "jain", limit=20)
    assert res["count"] > 0 and not res["no_exact_match"]
    assert all(d["jain_friendly"] and d["veg_type"] == "veg" for r in res["results"] for d in r["matching_dishes"])
    res = core.search_restaurants(ro_conn, Profile.from_input(diet="nonveg"), "egg biryani", city="Hyderabad", limit=20)
    assert res["count"] > 0
    assert all(d["veg_type"] == "egg" and "biryani" in d["name"].lower()
               for r in res["results"] for d in r["matching_dishes"])


def test_a_diet_filter_cannot_widen_what_the_profile_allows(ro_conn):
    res = core.search_restaurants(ro_conn, Profile.from_input(diet="veg"), "nonveg biryani", city="Hyderabad")
    assert res["count"] == 0 and res["no_exact_match"] is True


def test_exact_dish_name_matches_rank_before_cuisine_only_matches(ro_conn):
    res = core.search_restaurants(ro_conn, Profile.from_input(diet="nonveg"), "biryani", city="Hyderabad", limit=20)
    kinds = [r["matched_on"] for r in res["results"]]
    assert "dish_name" in kinds
    opened = [r for r in res["results"] if r["is_open"]]
    seen_other = False
    for r in opened:                                  # among open restaurants, dish-name matches come first
        if r["matched_on"] != "dish_name":
            seen_other = True
        else:
            assert not seen_other
    for r in res["results"]:
        if r["matched_on"] == "dish_name":
            assert "biryani" in r["matching_dishes"][0]["name"].lower()


def test_empty_query_is_never_no_exact_match(ro_conn):
    assert core.search_restaurants(ro_conn, Profile(diet="nonveg"), "")["no_exact_match"] is False
    assert core.search_restaurants(ro_conn, Profile(diet="nonveg"), "veg")["no_exact_match"] is False


def test_real_prices_for_royal_co_and_dragon_hub(ro_conn):
    def price(rid, name):
        return [r["price"] for r in ro_conn.execute(
            "SELECT price FROM dishes WHERE restaurant_id = ? AND name = ?", (rid, name))]
    assert 286 in price("R019", "Veg Manchurian (Large)")
    assert price("R067", "Veg Hakka Noodles (Regular)") == [341]      # never 286
