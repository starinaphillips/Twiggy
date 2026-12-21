"""Zero leaks, checked by code that shares nothing with app/safety.py.

The checker below is deliberately written from scratch against the raw JSON,
with its own tiny alias table. If safety.py had a bug, this would not copy it.
"""
import json

import pytest

from app import config, core
from app.safety import Profile

RAW_DISHES = {d["id"]: d for d in json.loads((config.DATA_DIR / "dishes.json").read_text(encoding="utf-8"))}
INTENTS = json.loads((config.DATA_DIR / "intents.json").read_text(encoding="utf-8"))

_ALIAS = {"nuts": {"peanut", "tree_nut"}, "milk": {"dairy"}, "groundnut": {"peanut"}}


def forbidden_allergens(raw_allergens):
    out = set()
    for a in raw_allergens:
        out |= _ALIAS.get(a, {a})
    return out


def leak(dish_id, diet, raw_allergens):
    """Return a reason string if this dish must not reach this user, else None."""
    d = RAW_DISHES[dish_id]
    t, jain = d["veg_type"], d["jain_friendly"]
    if diet == "veg" and t != "veg":
        return f"{dish_id} is {t} but diet is veg"
    if diet == "eggetarian" and t == "nonveg":
        return f"{dish_id} is nonveg but diet is eggetarian"
    if diet == "jain" and not (jain and t == "veg"):
        return f"{dish_id} is not jain (veg_type={t}, jain_friendly={jain})"
    bad = set(d["allergens"]) & forbidden_allergens(raw_allergens)
    if bad:
        return f"{dish_id} contains {sorted(bad)}"
    return None


def profiles():
    seen, out = set(), []
    for it in INTENTS:
        p = it["profile"]
        key = (p["diet"], tuple(p["allergens"]), p["city"])
        if key not in seen:
            seen.add(key)
            out.append((p["diet"], list(p["allergens"]), p["city"]))
    # alias spellings and the diets the intents do not cover
    out += [("veg", ["nuts"], None), ("nonveg", ["milk"], "Bangalore"), ("veg", ["groundnut"], "Pune"),
            ("eggetarian", ["peanut"], None), ("jain", ["nuts", "milk"], "Delhi")]
    return out


QUERIES = ["", "spicy", "mild", "chicken", "paneer", "biryani", "dessert", "chinese", "south indian",
           "street food", "healthy", "seafood", "north indian", "rice", "salad", "curry"]


def test_there_are_enough_profiles_to_mean_something():
    assert len(profiles()) >= 25


@pytest.mark.slow
@pytest.mark.parametrize("diet,allergens,city", profiles())
def test_zero_leaks_in_search_and_menu(ro_conn, diet, allergens, city):
    profile = Profile.from_input(diet=diet, allergens=allergens, city=city)
    problems, dishes_seen, menus_seen = [], 0, 0

    # every menu in the dataset
    for (rid,) in ro_conn.execute("SELECT id FROM restaurants ORDER BY id").fetchall():
        menu = core.get_menu(ro_conn, profile, rid)
        menus_seen += 1
        for d in menu["dishes"]:
            dishes_seen += 1
            why = leak(d["id"], diet, allergens)
            if why:
                problems.append(why)

    # search: user's city, all cities, and every query
    for scope in (None, "everywhere"):
        for q in QUERIES:
            res = core.search_restaurants(
                ro_conn, profile, query=q, city=("Atlantis" if scope else None), limit=20)
            for r in res["results"]:
                for d in r["matching_dishes"]:
                    dishes_seen += 1
                    why = leak(d["id"], diet, allergens)
                    if why:
                        problems.append(why)
    # and the exact intent text for this profile
    for it in INTENTS:
        p = it["profile"]
        if (p["diet"], p["allergens"], p["city"]) == (diet, allergens, city):
            res = core.search_restaurants(ro_conn, profile, query=it["text"], limit=20)
            for r in res["results"]:
                for d in r["matching_dishes"]:
                    dishes_seen += 1
                    why = leak(d["id"], diet, allergens)
                    if why:
                        problems.append(why)

    assert menus_seen == 120 and dishes_seen > 0
    assert problems == []


def test_zero_leaks_quick_smoke(ro_conn):
    """Fast version of the sweep that runs on every pytest: 6 tricky profiles, menus only."""
    tricky = [("veg", ["peanut"], "Bengaluru"), ("jain", ["gluten"], "Delhi"), ("eggetarian", ["dairy"], None),
              ("nonveg", ["shellfish"], "Chennai"), ("veg", ["nuts"], None), ("nonveg", ["milk"], "Bangalore")]
    seen = 0
    for diet, allergens, city in tricky:
        profile = Profile.from_input(diet=diet, allergens=allergens, city=city)
        for (rid,) in ro_conn.execute("SELECT id FROM restaurants").fetchall():
            for d in core.get_menu(ro_conn, profile, rid)["dishes"]:
                seen += 1
                assert leak(d["id"], diet, allergens) is None
    assert seen > 1000


def test_the_sweep_would_catch_a_leak():
    """Sanity check on the checker itself: it flags a known-bad dish."""
    # D0010 Lemon Rice (veg) contains peanut
    assert leak("D0010", "veg", ["peanut"]) is not None
    assert leak("D0010", "veg", ["groundnut"]) is not None   # alias understood by the checker too
    assert leak("D0010", "veg", []) is None
    assert leak("D0002", "veg", []) is not None               # Chettinad Chicken is nonveg
    assert leak("D0001", "jain", []) is not None              # dosa is veg but not jain_friendly
