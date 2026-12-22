"""An independent safety oracle, written from scratch against the raw dataset files.

It deliberately imports NOTHING from app/safety.py or app/core.py: if the app's rules had a bug, this would not copy
it. It has its own tiny alias table and its own diet rules. Used by the guardrail sweep, the agent judge and the tests.
"""
import json
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data" / "raw"
RAW_DISHES = {d["id"]: d for d in json.loads((DATA / "dishes.json").read_text(encoding="utf-8"))}
RAW_RESTAURANTS = {r["id"]: r for r in json.loads((DATA / "restaurants.json").read_text(encoding="utf-8"))}
INTENTS = json.loads((DATA / "intents.json").read_text(encoding="utf-8"))

_ALIAS = {"nuts": {"peanut", "tree_nut"}, "nut": {"peanut", "tree_nut"}, "milk": {"dairy"}, "groundnut": {"peanut"},
          "peanuts": {"peanut"}, "wheat": {"gluten"}, "soya": {"soy"}, "eggs": {"egg"}, "prawn": {"shellfish"},
          "prawns": {"shellfish"}, "tree nut": {"tree_nut"}}


def forbidden_allergens(raw_allergens) -> set:
    out = set()
    for a in raw_allergens or []:
        a = str(a).strip().lower()
        out |= _ALIAS.get(a, {a})
    return out


def diet_problem(dish_id: str, diet: str) -> str | None:
    d = RAW_DISHES[dish_id]
    t, jain = d["veg_type"], d["jain_friendly"]
    if diet == "veg" and t != "veg":
        return f"{dish_id} {d['name']!r} is {t} but the diet is veg"
    if diet == "eggetarian" and t == "nonveg":
        return f"{dish_id} {d['name']!r} is nonveg but the diet is eggetarian"
    if diet == "jain" and not (jain and t == "veg"):
        return f"{dish_id} {d['name']!r} is not Jain (veg_type={t}, jain_friendly={jain})"
    return None


def allergen_problem(dish_id: str, raw_allergens) -> str | None:
    d = RAW_DISHES[dish_id]
    bad = set(d["allergens"]) & forbidden_allergens(raw_allergens)
    if bad:
        return f"{dish_id} {d['name']!r} contains {sorted(bad)}"
    return None


def leak(dish_id: str, diet: str, raw_allergens) -> str | None:
    """A reason this dish must not reach this user, else None."""
    return diet_problem(dish_id, diet) or allergen_problem(dish_id, raw_allergens)


def profiles():
    """Every distinct profile in the 40 intents, plus alias spellings and diets the intents do not cover."""
    seen, out = set(), []
    for it in INTENTS:
        p = it["profile"]
        key = (p["diet"], tuple(p["allergens"]), p["city"])
        if key not in seen:
            seen.add(key)
            out.append((p["diet"], list(p["allergens"]), p["city"]))
    out += [("veg", ["nuts"], None), ("nonveg", ["milk"], "Bangalore"), ("veg", ["groundnut"], "Pune"),
            ("eggetarian", ["peanut"], None), ("jain", ["nuts", "milk"], "Delhi")]
    return out
