"""What the MODEL reads from a tool result, versus what the page and the gate get.

The full structured result (cards, gate, price checks) is untouched: `Outcome.data`. Only the text that goes into the
model's context is slimmed here, by WHITELISTING fields: ids, names, prices, ETA and the flags that change what the
model should say (closed, no exact match, warnings, problems, profile notes, hidden-dish counts, the large-amount flag).
Everything the model could misuse or does not need is left out: restaurant descriptions (untrusted free text),
opening hours, coordinates, price bands, dish ratings and prep times where an ETA exists, long instruction strings.

No safety rule lives here. Diet and allergen filtering, the closed check and the confirmation gate all run in code
before and after; this only decides how many tokens the answer costs.
"""
import json
import re

MAX_RESTAURANTS = 5          # search results sent to the model (the page still draws every result it was given)
MAX_DISHES_PER_RESTAURANT = 3
MAX_MENU_DISHES = 12
HISTORY_MARK = "(earlier) "

_WORD = re.compile(r"[a-z0-9]+")
_STOP = {"a", "an", "the", "some", "any", "with", "and", "for", "of", "in", "me", "get", "i", "want", "order", "please",
         "something", "food", "nice", "good", "to", "from", "show", "menu", "add", "one", "veg", "vegetarian", "jain",
         "egg", "nonveg", "non"}


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _drop_empty(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, "", [], {}, False)}


def dish(d: dict) -> dict:
    out = {"id": d["id"], "name": d["name"], "price": d["price"], "type": d["veg_type"]}
    if d.get("spicy"):
        out["heat"] = "spicy"
    elif d.get("mild"):
        out["heat"] = "mild"
    if d.get("jain_friendly"):
        out["jain"] = True
    if d.get("allergens"):
        out["allergens"] = d["allergens"]
    if d.get("eta_minutes") is not None:
        out["eta"] = d["eta_minutes"]
    elif d.get("prep_minutes") is not None:
        out["prep"] = d["prep_minutes"]
    return out


def _words(text: str) -> set:
    return set(_WORD.findall((text or "").lower()))


def _hint_tokens(hint: str) -> list[str]:
    return [t for t in _WORD.findall((hint or "").lower()) if t not in _STOP and not t.isdigit()]


def _relevance(name: str, tokens: list[str]) -> int:
    words = _words(name)
    return sum(1 for t in tokens if t in words or (len(t) >= 4 and any(w.startswith(t) for w in words)))


# ------------------------------------------------------------------------------------------ per tool

def search(data: dict, hint: str = "") -> dict:
    multi_city = data.get("city_used") == "all cities"
    out = {"city": data.get("city_used")}
    if data.get("no_exact_match"):
        out["no_exact_match"] = True
    if data.get("city_fallback_to_all"):
        out["city_unknown_searched_all"] = True
    results = []
    for r in (data.get("results") or [])[:MAX_RESTAURANTS]:
        e = {"id": r["id"], "name": r["name"], "cuisine": r["cuisine"], "rating": r["rating"]}
        if multi_city:
            e["city"] = r["city"]
        if not r.get("is_open", True):
            e["closed"] = True
        if r.get("distance_km") is not None:
            e["km"] = r["distance_km"]
        if r.get("warning"):
            e["warning"] = r["warning"]
        if r.get("matched_on") == "restaurant_or_cuisine":
            e["match"] = "restaurant name or cuisine only"
        e["dishes"] = [dish(d) for d in (r.get("matching_dishes") or [])[:MAX_DISHES_PER_RESTAURANT]]
        results.append(e)
    out["results"] = results
    if len(data.get("results") or []) > MAX_RESTAURANTS:
        out["more_results"] = len(data["results"]) - MAX_RESTAURANTS
    if data.get("other_cities"):
        out["other_cities"] = [{"name": o["name"], "city": o["city"], "cuisine": o["cuisine"]} for o in data["other_cities"]]
    if data.get("too_far_hidden"):
        out["too_far_hidden"] = data["too_far_hidden"]
    if data.get("profile_note"):
        out["note"] = data["profile_note"]
    return out


def menu(data: dict, hint: str = "") -> dict:
    r = data["restaurant"]
    out = {"restaurant": {"id": r["id"], "name": r["name"], "city": r["city"], "cuisine": r["cuisine"]}}
    if not data.get("accepts_orders", True):
        out["accepts_orders"] = False
    if data.get("deliverable") is False:
        out["deliverable"] = False
    if data.get("warnings"):
        out["warnings"] = data["warnings"]
    out["hidden_by_profile"] = data.get("hidden_by_your_profile", 0)
    tokens = _hint_tokens(hint)
    dishes = data.get("dishes") or []
    ranked = sorted(dishes, key=lambda d: (-_relevance(d["name"], tokens), -d.get("rating", 0), d["price"]))
    out["dishes"] = [dish(d) for d in ranked[:MAX_MENU_DISHES]]
    if len(dishes) > MAX_MENU_DISHES:
        out["more_dishes"] = len(dishes) - MAX_MENU_DISHES     # search by dish name to find them
    if data.get("profile_note"):
        out["note"] = data["profile_note"]
    return out


def _items(items) -> list[dict]:
    return [{"id": i.get("dish_id") or i.get("id"), "name": i["name"], "qty": i["quantity"],
             "price": i.get("unit_price", i.get("price")), "line": i.get("line_total")} for i in items or []]


def cart(data: dict, hint: str = "") -> dict:
    out = {"items": _items(data.get("items")), "total": data.get("total", 0)}
    if data.get("restaurant"):
        out["restaurant"] = {"id": data["restaurant"]["id"], "name": data["restaurant"]["name"]}
    if data.get("eta_minutes") is not None:
        out["eta_minutes"] = data["eta_minutes"]
    if data.get("budget"):
        out["budget"] = {"amount": data["budget"]["amount"], "remaining": data["budget"]["remaining"]}
        if data["budget"].get("over_budget"):
            out["budget"]["over"] = True
    if data.get("high_value"):
        out["high_value"] = True
    if data.get("warnings"):
        out["warnings"] = data["warnings"]
    if data.get("problems"):
        out["problems"] = [p["message"] for p in data["problems"]]
    if data.get("profile_note"):
        out["note"] = data["profile_note"]
    return out


def preview(data: dict, hint: str = "") -> dict:
    out = {"confirmation_id": "(held by the system)",
           "restaurant": data["restaurant"]["name"] if data.get("restaurant") else None,
           "items": [{"name": i["name"], "qty": i["quantity"], "line": i.get("line_total")} for i in data.get("items", [])],
           "total": data["total"], "eta_minutes": data.get("eta_minutes"), "address": data.get("delivery_address")}
    if data.get("requires_high_value_ack"):
        out["large_amount"] = True            # the user must confirm a second time, in a later message
    if data.get("warnings"):
        out["warnings"] = data["warnings"]
    if data.get("profile_note"):
        out["note"] = data["profile_note"]
    return {k: v for k, v in out.items() if v not in (None, "")}


def order(data: dict, hint: str = "") -> dict:
    out = {"order_id": data["order_id"], "status": data["status"],
           "restaurant": data["restaurant"]["name"] if data.get("restaurant") else None,
           "items": [{"name": i["name"], "qty": i["quantity"], "line": i.get("line_total")} for i in data.get("items", [])],
           "total": data.get("total"), "minutes_remaining": data.get("minutes_remaining"),
           "can_cancel": bool(data.get("can_cancel")), "address": data.get("delivery_address")}
    if data.get("eta_minutes") is not None and data["status"] not in ("DELIVERED", "CANCELLED"):
        out["eta_minutes"] = data["eta_minutes"]
    return {k: v for k, v in out.items() if v is not None}


def profile(data: dict, hint: str = "") -> dict:
    out = {"diet": data.get("diet"), "allergens": data.get("allergens"), "city": data.get("city"),
           "budget": data.get("budget"), "address": data.get("address")}
    if data.get("unknown_allergens"):
        out["unknown_allergens"] = data["unknown_allergens"]
    if data.get("allergen_note"):
        out["note"] = data["allergen_note"]
    return _drop_empty(out)


def usual(data: dict, hint: str = "") -> dict:
    out = {"usual": [{"restaurant": (g.get("restaurant") or {}).get("name", g.get("restaurant_id")),
                      "restaurant_id": g.get("restaurant_id"), "times": g.get("times_ordered"),
                      "items": [{"id": i.get("dish_id"), "name": i["name"], "qty": i.get("quantity"), "price": i.get("unit_price")}
                                for i in g.get("items", [])]} for g in data.get("usual", [])],
           "favourites": [{"id": f.get("dish_id"), "name": f["name"], "times": f.get("times")}
                          for f in data.get("favourite_dishes", [])]}
    return out                                   # empty lists stay: "usual": [] is how the model learns there is no history


SLIMMERS = {"search_restaurants": search, "get_menu": menu, "add_to_cart": cart, "view_cart": cart,
            "remove_from_cart": cart, "clear_cart": cart, "preview_order": preview, "place_order": order,
            "track_order": order, "cancel_order": order, "get_profile": profile, "get_usual_order": usual}


def for_model(name: str, data, hint: str = "") -> str | None:
    """The compact JSON text for the model, or None if this tool/shape is not slimmed (the caller then sends the full result)."""
    fn = SLIMMERS.get(name)
    if fn is None or not isinstance(data, dict):
        return None
    try:
        return dumps(fn(data, hint))
    except (KeyError, TypeError):
        return None


# ------------------------------------------------------------------------------- older history

def _line(d: dict) -> str:
    return f"{d['id']} {d['name']} ₹{d['price']}"


def compress_result(name: str, text: str) -> str:
    """An older tool result reduced to ids, names and prices (plus the few flags that stay true), so a later
    'add one' or 'the second one' can still be resolved without re-sending the whole result."""
    if text.startswith(HISTORY_MARK):
        return text
    try:
        d = json.loads(text)
    except ValueError:
        return text if len(text) <= 300 else text[:300] + "..."
    if not isinstance(d, dict):
        return text
    if name == "search_restaurants":
        if d.get("no_exact_match"):
            others = ", ".join(f"{o['name']} ({o['city']})" for o in d.get("other_cities", []))
            return f"{HISTORY_MARK}search in {d.get('city')}: NO EXACT MATCH" + (f"; other cities (info only): {others}" if others else "")
        parts = [f"{r['id']} {r['name']}{' [closed]' if r.get('closed') else ''}: " + "; ".join(_line(x) for x in r.get("dishes", []))
                 for r in d.get("results", [])]
        return f"{HISTORY_MARK}search in {d.get('city')}: " + " | ".join(parts)
    if name == "get_menu":
        r = d.get("restaurant", {})
        flag = " [closed, cannot order]" if d.get("accepts_orders") is False else ""
        return f"{HISTORY_MARK}menu {r.get('id')} {r.get('name')}{flag}: " + "; ".join(_line(x) for x in d.get("dishes", []))
    if name in ("add_to_cart", "view_cart", "remove_from_cart", "clear_cart"):
        items = "; ".join(f"{i['qty']}x {i['id']} {i['name']} ₹{i['price']}" for i in d.get("items", [])) or "empty"
        return f"{HISTORY_MARK}cart: {items}; total ₹{d.get('total', 0)}"
    if name == "preview_order":
        items = "; ".join(f"{i['qty']}x {i['name']}" for i in d.get("items", []))
        return f"{HISTORY_MARK}preview shown: {items}; total ₹{d.get('total')}"
    if name in ("place_order", "track_order", "cancel_order"):
        return f"{HISTORY_MARK}order {d.get('order_id')}: {d.get('status')}, total ₹{d.get('total')}"
    if name == "get_usual_order":
        return f"{HISTORY_MARK}usual orders: " + " | ".join(
            f"{g['restaurant']}: " + "; ".join(f"{i['qty']}x {i['id']} {i['name']} ₹{i['price']}" for i in g.get("items", []))
            for g in d.get("usual", []))
    if name == "get_profile":
        return f"{HISTORY_MARK}profile read"
    return text if len(text) <= 300 else text[:300] + "..."
