"""The single owner of business logic. REST, MCP tools and the agent only call these functions.

Step 2 holds the read side (search, menu). Step 3 adds cart and orders here too.

Rule of this file: a dish is never returned to a caller unless
safety.dish_is_safe() said yes for that caller's profile.
"""
import json
import math
import re
from functools import lru_cache

from . import config, safety
from .errors import TwiggyError
from .safety import Profile

MAX_LIMIT = 20
_STOPWORDS = {"a", "an", "the", "some", "any", "with", "and", "for", "of", "in", "me", "get", "i",
              "want", "order", "please", "something", "food", "nice", "good", "to", "from"}


# ------------------------------------------------------------------ helpers

@lru_cache(maxsize=None)
def _parse_allergens(raw: str) -> tuple:
    return tuple(json.loads(raw))


def _dish_from_row(row) -> dict:
    return {
        "id": row["id"], "restaurant_id": row["restaurant_id"], "name": row["name"],
        "veg_type": row["veg_type"], "jain_friendly": bool(row["jain_friendly"]),
        "spice_level": row["spice_level"], "allergens": list(_parse_allergens(row["allergens"])),
        "price": row["price"], "prep_minutes": row["prep_minutes"], "rating": row["rating"],
    }


def dish_out(d: dict) -> dict:
    """What a caller sees about a dish. Text fields pass through the sanitiser."""
    return {
        "id": d["id"], "name": safety.sanitize_text(d["name"]), "price": d["price"],
        "veg_type": d["veg_type"], "jain_friendly": d["jain_friendly"],
        "spice_level": d["spice_level"],
        "spicy": d["spice_level"] >= config.SPICY_MIN,
        "mild": d["spice_level"] <= config.MILD_MAX,
        "allergens": d["allergens"], "prep_minutes": d["prep_minutes"], "rating": d["rating"],
    }


def restaurant_out(r) -> dict:
    return {
        "id": r["id"], "name": safety.sanitize_text(r["name"]), "city": r["city"],
        "cuisine": r["cuisine"], "rating": r["rating"], "price_band": r["price_band"],
        "open_hours": r["open_hours"],            # display text only
        "is_open": bool(r["is_open"]),            # the real signal
        "description": safety.sanitize_text(r["description"]),
    }


@lru_cache(maxsize=None)
def _words(text: str) -> frozenset:
    return frozenset(re.findall(r"[a-z0-9]+", text.lower()))


def _tokens(query: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", (query or "").lower()) if t not in _STOPWORDS]


def _token_hit(token: str, words) -> bool:
    forms = {token}
    if len(token) > 3 and token.endswith("s"):
        forms.add(token[:-1])
    if len(token) > 4 and token.endswith("es"):
        forms.add(token[:-2])
    for f in forms:
        if f in words:
            return True
        if len(f) >= 4 and any(w.startswith(f) for w in words):
            return True
    return False


def _score(tokens: list[str], words) -> int:
    return sum(1 for t in tokens if _token_hit(t, words))


def _all_cities(conn) -> list[str]:
    return [r[0] for r in conn.execute("SELECT DISTINCT city FROM restaurants ORDER BY city")]


# ------------------------------------------------------------------- search

def search_restaurants(conn, profile: Profile, query: str = "", city: str | None = None,
                       cuisine: str | None = None, max_price: int | None = None,
                       min_spice: int | None = None, max_spice: int | None = None,
                       only_open: bool = False, limit: int = 8) -> dict:
    """Find restaurants with at least one dish that matches AND is safe for this profile.

    Spice is 0..5: spicy means >= 4, mild means <= 1.
    A restaurant with no safe matching dish is simply absent.
    """
    limit = max(1, min(int(limit or 8), MAX_LIMIT))
    known = _all_cities(conn)
    cities, fallback = safety.resolve_cities(known, city if city else profile.city)
    tokens = _tokens(query)

    def candidates(city_list):
        marks = ",".join("?" * len(city_list))
        sql = f"SELECT * FROM restaurants WHERE city IN ({marks})"
        args = list(city_list)
        if only_open:
            sql += " AND is_open = 1"
        out = []
        for r in conn.execute(sql, args):
            if cuisine and cuisine.lower() not in r["cuisine"].lower():
                continue
            out.append(r)
        return out

    def scored(restaurants):
        """[(restaurant, best_score, [(score, dish), ...])] using only safe, filtered dishes."""
        found = []
        if not restaurants:
            return found
        marks = ",".join("?" * len(restaurants))
        by_restaurant = {}
        for row in conn.execute(f"SELECT * FROM dishes WHERE restaurant_id IN ({marks}) ORDER BY id",
                                [r["id"] for r in restaurants]):
            by_restaurant.setdefault(row["restaurant_id"], []).append(row)
        for r in restaurants:
            base = _words(r["name"]) | _words(r["cuisine"])
            matches = []
            for row in by_restaurant.get(r["id"], []):
                d = _dish_from_row(row)
                if not safety.dish_is_safe(d, profile):
                    continue
                if max_price is not None and d["price"] > max_price:
                    continue
                if min_spice is not None and d["spice_level"] < min_spice:
                    continue
                if max_spice is not None and d["spice_level"] > max_spice:
                    continue
                matches.append((_score(tokens, base | _words(d["name"])), d))
            if matches:
                found.append((r, max(s for s, _ in matches), matches))
        return found

    def build(found, min_score):
        results = []
        for r, best, matches in found:
            if best < min_score:
                continue
            top = sorted((m for m in matches if m[0] >= min_score),
                         key=lambda m: (-m[0], -m[1]["rating"], m[1]["price"]))[:5]
            entry = restaurant_out(r)
            entry["matching_dishes"] = [dish_out(d) for _, d in top]
            results.append((best, entry))
        results.sort(key=lambda x: (not x[1]["is_open"], -x[0], -x[1]["rating"], x[1]["id"]))
        return [e for _, e in results][:limit]

    found = scored(candidates(cities))
    n = len(tokens)
    partial = False
    results = build(found, n)                     # every word matched
    if not results and n >= 2:
        results = build(found, math.ceil(n / 2))  # at least half the words matched
        partial = bool(results)

    other_cities = []
    if not fallback and n >= 1 and (not results or partial):
        # No exact match in the user's city. Show where an exact match exists, but keep it separate:
        # these are NOT orderable from this address and carry no dishes.
        elsewhere = [c for c in known if c not in cities]
        need = n if n < 2 else math.ceil(n / 2)
        hits = [(best, r) for r, best, _ in scored(candidates(elsewhere)) if best >= need]
        if hits:
            top_score = max(b for b, _ in hits)      # only the closest matches, not every loose one
            closest = sorted((x for x in hits if x[0] == top_score),
                             key=lambda x: (not x[1]["is_open"], -x[1]["rating"], x[1]["id"]))
            other_cities = [{"id": r["id"], "name": safety.sanitize_text(r["name"]), "city": r["city"],
                             "cuisine": r["cuisine"], "is_open": bool(r["is_open"])}
                            for _, r in closest[:5]]

    return {
        "city_used": cities[0] if len(cities) == 1 else "all cities",
        "city_fallback_to_all": fallback,
        "partial_match": partial,
        "count": len(results),
        "results": results,
        "other_cities": other_cities,
    }


# --------------------------------------------------------------------- menu

def get_menu(conn, profile: Profile, restaurant_id: str) -> dict:
    r = conn.execute("SELECT * FROM restaurants WHERE id = ?", (restaurant_id,)).fetchone()
    if r is None:
        raise TwiggyError("restaurant_not_found", f"No restaurant with id {restaurant_id!r}.")
    dishes = [_dish_from_row(row) for row in
              conn.execute("SELECT * FROM dishes WHERE restaurant_id = ? ORDER BY id", (restaurant_id,))]
    safe = [d for d in dishes if safety.dish_is_safe(d, profile)]
    return {
        "restaurant": restaurant_out(r),
        "accepts_orders": safety.restaurant_accepts_orders(r),
        "dishes": [dish_out(d) for d in safe],
        "hidden_by_your_profile": len(dishes) - len(safe),
    }
