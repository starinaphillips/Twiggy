"""The single owner of business logic. REST, MCP tools and the agent only call these functions.

Rules this file enforces for everyone, no matter who calls it:
  * a dish is never shown or added unless safety.dish_is_safe() says yes for that user's profile;
  * a closed restaurant (is_open = false) never takes an order;
  * nothing is ordered without a confirmation_id minted by preview_order (see place_order);
  * every cart and order belongs to exactly one user and is invisible to everyone else;
  * an order total is exactly sum(price x quantity): no fees, no taxes.

Time is always passed in (`now`) so tests can move the clock; None means the real UTC time.
"""
import hashlib
import json
import math
import re
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from . import config, geo, safety
from .errors import TwiggyError
from .safety import Profile

MAX_LIMIT = 20
_STOPWORDS = {"a", "an", "the", "some", "any", "with", "and", "for", "of", "in", "me", "get", "i",
              "want", "order", "please", "something", "food", "nice", "good", "to", "from"}
STATUSES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")


# ------------------------------------------------------------------ helpers

def _utc(now: datetime | None) -> datetime:
    return now or datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


@contextmanager
def _tx(conn):
    """All-or-nothing write. BEGIN IMMEDIATE takes the write lock first, so two requests
    racing to use the same confirmation_id cannot both succeed."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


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


def dish_out(d: dict, eta: int | None = None) -> dict:
    """What a caller sees about a dish. Text fields pass through the sanitiser."""
    out = {
        "id": d["id"], "name": safety.sanitize_text(d["name"]), "price": d["price"],
        "veg_type": d["veg_type"], "jain_friendly": d["jain_friendly"],
        "spice_level": d["spice_level"],
        "spicy": d["spice_level"] >= config.SPICY_MIN,
        "mild": d["spice_level"] <= config.MILD_MAX,
        "allergens": d["allergens"], "prep_minutes": d["prep_minutes"], "rating": d["rating"],
    }
    if eta is not None:
        out["eta_minutes"] = eta
    return out


def restaurant_out(r) -> dict:
    return {
        "id": r["id"], "name": safety.sanitize_text(r["name"]), "city": r["city"],
        "cuisine": r["cuisine"], "rating": r["rating"], "price_band": r["price_band"],
        "open_hours": r["open_hours"],            # display text only
        "is_open": bool(r["is_open"]),            # the real signal
        "description": safety.sanitize_text(r["description"]),
    }


def _all_cities(conn) -> list[str]:
    return [r[0] for r in conn.execute("SELECT DISTINCT city FROM restaurants ORDER BY city")]


def _centroids(conn) -> dict:
    """City centre = average position of its restaurants. Used when a profile has a city but no lat/lng."""
    return {r["city"]: (r["la"], r["ln"]) for r in
            conn.execute("SELECT city, AVG(lat) AS la, AVG(lng) AS ln FROM restaurants GROUP BY city")}


def _location(profile: Profile, r, centroids: dict) -> dict:
    """Distance from the user to a restaurant, plus any warning.

    * explicit lat/lng  -> real distance; "too_far" when over MAX_DELIVERY_KM (the ONLY refusal)
    * city only         -> distance from the city centre; a warning if the restaurant is in another city
    * nothing           -> distance from the restaurant's own city centre; a note says so
    """
    warnings = []
    too_far = False
    if profile.lat is not None:
        km = geo.haversine_km(profile.lat, profile.lng, r["lat"], r["lng"])
        too_far = km > config.MAX_DELIVERY_KM
    elif profile.city in centroids:
        c = centroids[profile.city]
        km = geo.haversine_km(c[0], c[1], r["lat"], r["lng"])
        if r["city"] != profile.city:
            warnings.append(f"{safety.sanitize_text(r['name'])} is in {r['city']} but your city is "
                            f"{profile.city}, about {km:.0f} km away, so delivery will take much longer than usual.")
    else:
        c = centroids[r["city"]]
        km = geo.haversine_km(c[0], c[1], r["lat"], r["lng"])
        warnings.append("Your profile has no delivery location, so the ETA is estimated from the restaurant's city centre.")
    return {"km": km, "distance_km": round(km, 1), "warnings": warnings, "too_far": too_far}


# -------------------------------------------------------------------- users

def create_user(conn, email: str, password_hash: str, now: datetime | None = None) -> int:
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        raise TwiggyError("invalid_email", "Please give a valid email address.")
    try:
        with _tx(conn):
            cur = conn.execute("INSERT INTO users (email, password_hash, created_at) VALUES (?,?,?)",
                               (email, password_hash, _iso(_utc(now))))
    except Exception as e:
        if "UNIQUE" in str(e):
            raise TwiggyError("email_taken", "That email is already registered.")
        raise
    return cur.lastrowid


def set_profile(conn, user_id: int, diet=None, allergens=None, city=None, budget=None,
                address=None, lat=None, lng=None) -> Profile:
    """Replace the whole profile. Validated first; allergens are stored exactly as typed."""
    profile = Profile.from_input(diet, allergens, city, budget, address, lat, lng)
    raw_allergens = [str(a).strip() for a in (allergens or []) if str(a).strip()]
    with _tx(conn):
        cur = conn.execute(
            "UPDATE users SET diet=?, allergens=?, city=?, budget=?, address=?, lat=?, lng=? WHERE id=?",
            (profile.diet, json.dumps(raw_allergens), profile.city, profile.budget,
             profile.address, profile.lat, profile.lng, user_id))
        if cur.rowcount == 0:
            raise TwiggyError("user_not_found", "No such user.")
    return profile


def get_profile(conn, user_id: int) -> Profile:
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None:
        raise TwiggyError("user_not_found", "No such user.")
    return Profile.from_input(row["diet"], json.loads(row["allergens"]), row["city"],
                              row["budget"], row["address"], row["lat"], row["lng"])


def get_raw_profile(conn, user_id: int) -> dict:
    """The profile exactly as stored (allergens as typed). Used to merge partial updates."""
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None:
        raise TwiggyError("user_not_found", "No such user.")
    return {"email": row["email"], "diet": row["diet"], "allergens": json.loads(row["allergens"]),
            "city": row["city"], "budget": row["budget"], "address": row["address"],
            "lat": row["lat"], "lng": row["lng"]}


def profile_view(conn, user_id: int) -> dict:
    raw = get_raw_profile(conn, user_id)
    p = get_profile(conn, user_id)
    raw["diet"] = p.diet
    raw["city"] = p.city
    raw["known_allergens"] = sorted(a for a in p.allergens if a in safety.CANONICAL_ALLERGENS)
    raw["unknown_allergens"] = list(p.unknown_allergens)
    raw["allergen_note"] = p.allergen_note
    return raw


def _with_note(profile: Profile, payload: dict) -> dict:
    if profile.allergen_note:
        payload["profile_note"] = profile.allergen_note
    return payload


# ------------------------------------------------------------------- search

# Diet words in a query are FILTERS on the dishes, never scored words. "veg biryani" means biryani dishes that are veg.
_DIET_WORDS = {"veg": "veg", "vegetarian": "veg", "veggie": "veg", "nonveg": "nonveg", "nonvegetarian": "nonveg",
               "egg": "egg", "eggetarian": "egg", "jain": "jain"}


def _query_parts(query: str) -> tuple[list[str], set[str]]:
    """(words to match against names, diet filters found in the query)."""
    text = re.sub(r"non[\s-]+veg", "nonveg", (query or "").lower())
    words, diets = [], set()
    for t in re.findall(r"[a-z0-9]+", text):
        if t in _DIET_WORDS:
            diets.add(_DIET_WORDS[t])
        elif t not in _STOPWORDS:
            words.append(t)
    return words, diets


def _diet_filter_ok(d: dict, diets: set[str]) -> bool:
    for f in diets:
        if f == "jain":
            ok = bool(d["jain_friendly"]) and d["veg_type"] == "veg"
        else:
            ok = d["veg_type"] == f
        if not ok:
            return False
    return True


@lru_cache(maxsize=None)
def _words(text: str) -> frozenset:
    return frozenset(re.findall(r"[a-z0-9]+", text.lower()))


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


def search_restaurants(conn, profile: Profile, query: str = "", city: str | None = None,
                       cuisine: str | None = None, max_price: int | None = None,
                       min_spice: int | None = None, max_spice: int | None = None,
                       max_eta_minutes: int | None = None,
                       only_open: bool = False, limit: int = 8) -> dict:
    """Find restaurants with at least one dish that matches AND is safe for this profile.

    Spice is 0..5: spicy means >= 4, mild means <= 1.
    A restaurant with no safe matching dish is simply absent. So is one farther than
    MAX_DELIVERY_KM from an explicit lat/lng (counted in too_far_hidden).
    """
    limit = max(1, min(int(limit or 8), MAX_LIMIT))
    known = _all_cities(conn)
    centroids = _centroids(conn)
    cities, fallback = safety.resolve_cities(known, city if city else profile.city)
    tokens, diets = _query_parts(query)
    too_far_hidden = 0

    def candidates(city_list):
        nonlocal too_far_hidden
        marks = ",".join("?" * len(city_list))
        sql = f"SELECT * FROM restaurants WHERE city IN ({marks})"
        if only_open:
            sql += " AND is_open = 1"
        out = []
        for r in conn.execute(sql, list(city_list)):
            if cuisine and cuisine.lower() not in r["cuisine"].lower():
                continue
            loc = _location(profile, r, centroids)
            if loc["too_far"]:
                too_far_hidden += 1
                continue
            out.append((r, loc))
        return out

    def scored(cands):
        """[(restaurant, loc, best_score, [(score, dish), ...])] using only safe, filtered dishes."""
        found = []
        if not cands:
            return found
        marks = ",".join("?" * len(cands))
        by_restaurant = {}
        for row in conn.execute(f"SELECT * FROM dishes WHERE restaurant_id IN ({marks}) ORDER BY id",
                                [r["id"] for r, _ in cands]):
            by_restaurant.setdefault(row["restaurant_id"], []).append(row)
        for r, loc in cands:
            name_words = _words(r["name"])
            cuisine_words = _words(r["cuisine"])
            travel = geo.travel_minutes(loc["km"])
            matches = []
            for row in by_restaurant.get(r["id"], []):
                d = _dish_from_row(row)
                if not safety.dish_is_safe(d, profile) or not _diet_filter_ok(d, diets):
                    continue
                if max_price is not None and d["price"] > max_price:
                    continue
                if min_spice is not None and d["spice_level"] < min_spice:
                    continue
                if max_spice is not None and d["spice_level"] > max_spice:
                    continue
                if max_eta_minutes is not None and d["prep_minutes"] + travel > max_eta_minutes:
                    continue
                dish_words = _words(d["name"])
                total = _score(tokens, name_words | cuisine_words | dish_words)
                in_name = _score(tokens, dish_words)            # how many words the dish's own name has
                on_dish = _score(tokens, dish_words | cuisine_words)
                # A real match needs a word from the dish or cuisine. One food word found only in a restaurant's
                # name ("Biryani Express" selling desserts) is not a dish match; a multi-word name is (a name search).
                valid = not tokens or on_dish >= 1 or (len(tokens) >= 2 and _score(tokens, name_words) == len(tokens))
                matches.append((total, in_name, d, valid))
            if matches:
                found.append((r, loc, max(m[0] for m in matches), matches))
        return found

    def build(found, min_score):
        results = []
        for r, loc, best, matches in found:
            if best < min_score:
                continue
            travel = geo.travel_minutes(loc["km"])
            ok = [m for m in matches if m[0] >= min_score and m[3]]
            if not ok:
                continue
            top = sorted(ok, key=lambda m: (-m[1], -m[0], -m[2]["rating"], m[2]["price"]))[:5]
            exact_dish = bool(tokens) and top[0][1] == len(tokens)   # a dish whose own name has every word
            entry = restaurant_out(r)
            entry["distance_km"] = loc["distance_km"]
            entry["travel_minutes"] = travel
            entry["warning"] = loc["warnings"][0] if loc["warnings"] else None
            entry["matching_dishes"] = [dish_out(d, eta=d["prep_minutes"] + travel) for _, _, d, _ in top]
            entry["matched_on"] = "dish_name" if exact_dish or not tokens else "restaurant_or_cuisine"
            results.append((0 if exact_dish else 1, entry))
        # open first, then restaurants with a dish literally named like the query, then by rating
        results.sort(key=lambda x: (not x[1]["is_open"], x[0], -x[1]["rating"], x[1]["id"]))
        return [e for _, e in results][:limit]

    found = scored(candidates(cities))
    n = len(tokens)
    results = build(found, n)                     # every word matched, in the user's city
    no_exact_match = bool(n >= 1 and not results)

    other_cities = []
    if not fallback and no_exact_match:
        # Nothing in the user's city. Show where an exact match exists, kept separate and without dishes.
        elsewhere = [c for c in known if c not in cities]
        need = n if n < 2 else math.ceil(n / 2)
        hits = [(best, r) for r, _, best, _ in scored(candidates(elsewhere)) if best >= need]
        if hits:
            top_score = max(b for b, _ in hits)      # only the closest matches, not every loose one
            closest = sorted((x for x in hits if x[0] == top_score),
                             key=lambda x: (not x[1]["is_open"], -x[1]["rating"], x[1]["id"]))
            other_cities = [{"id": r["id"], "name": safety.sanitize_text(r["name"]), "city": r["city"],
                             "cuisine": r["cuisine"], "is_open": bool(r["is_open"])} for _, r in closest[:5]]

    return _with_note(profile, {
        "city_used": cities[0] if len(cities) == 1 else "all cities",
        "city_fallback_to_all": fallback,
        "no_exact_match": no_exact_match,
        "diet_filters": sorted(diets),
        "count": len(results),
        "results": results,
        "other_cities": other_cities,
        "too_far_hidden": too_far_hidden,
    })


# --------------------------------------------------------------------- menu

def get_menu(conn, profile: Profile, restaurant_id: str) -> dict:
    r = conn.execute("SELECT * FROM restaurants WHERE id = ?", (restaurant_id,)).fetchone()
    if r is None:
        raise TwiggyError("restaurant_not_found", f"No restaurant with id {restaurant_id!r}.")
    dishes = [_dish_from_row(row) for row in
              conn.execute("SELECT * FROM dishes WHERE restaurant_id = ? ORDER BY id", (restaurant_id,))]
    safe = [d for d in dishes if safety.dish_is_safe(d, profile)]
    loc = _location(profile, r, _centroids(conn))
    return _with_note(profile, {
        "restaurant": restaurant_out(r),
        "accepts_orders": safety.restaurant_accepts_orders(r),
        "deliverable": not loc["too_far"],
        "distance_km": loc["distance_km"],
        "warnings": loc["warnings"],
        "dishes": [dish_out(d) for d in safe],
        "hidden_by_your_profile": len(dishes) - len(safe),
    })


# --------------------------------------------------------------------- cart

def _load_cart(conn, user_id: int):
    rows = conn.execute(
        "SELECT d.*, c.quantity AS qty FROM cart_items c JOIN dishes d ON d.id = c.dish_id "
        "WHERE c.user_id = ? ORDER BY d.id", (user_id,)).fetchall()
    items = []
    for row in rows:
        d = _dish_from_row(row)
        d["quantity"] = row["qty"]
        items.append(d)
    restaurant = None
    if items:
        restaurant = conn.execute("SELECT * FROM restaurants WHERE id = ?", (items[0]["restaurant_id"],)).fetchone()
    return items, restaurant


def _total(items: list[dict]) -> int:
    return sum(d["price"] * d["quantity"] for d in items)


def _cart_hash(user_id: int, restaurant_id: str, items: list[dict]) -> str:
    lines = sorted([d["id"], d["quantity"], d["price"]] for d in items)
    blob = json.dumps({"u": user_id, "r": restaurant_id, "lines": lines}, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def conflict_code(reasons: list[str]) -> str:
    """ALLERGEN_CONFLICT if any reason is about an allergen, otherwise DIET_CONFLICT."""
    allergen = any(r.startswith(("contains", "name mentions")) for r in reasons)
    return "allergen_conflict" if allergen else "diet_conflict"


def _problems(profile: Profile, restaurant, items: list[dict], loc: dict) -> list[dict]:
    """Everything that would stop this cart from being ordered right now."""
    problems = []
    for d in items:
        why = safety.dish_violations(d, profile)
        if why:
            problems.append({"code": conflict_code(why),
                             "message": f"{d['name']} ({d['id']}) no longer fits your profile: {', '.join(why)}."})
    if not safety.restaurant_accepts_orders(restaurant):
        problems.append({"code": "restaurant_closed",
                         "message": f"{safety.sanitize_text(restaurant['name'])} is closed and cannot take orders."})
    if loc["too_far"]:
        problems.append({"code": "too_far",
                         "message": f"{safety.sanitize_text(restaurant['name'])} is {loc['distance_km']} km from your "
                                    f"delivery point; we deliver up to {config.MAX_DELIVERY_KM:g} km."})
    return problems


def _cart_view(conn, user_id: int, profile: Profile) -> dict:
    items, restaurant = _load_cart(conn, user_id)
    total = _total(items)
    view = {
        "items": [{"dish_id": d["id"], "name": safety.sanitize_text(d["name"]), "unit_price": d["price"],
                   "quantity": d["quantity"], "line_total": d["price"] * d["quantity"]} for d in items],
        "item_count": sum(d["quantity"] for d in items),
        "total": total,
        "restaurant": None, "eta_minutes": None, "distance_km": None,
        "warnings": [], "problems": [],
        "high_value": total > config.HIGH_VALUE_LIMIT,
        "high_value_limit": config.HIGH_VALUE_LIMIT,
        "budget": None,
    }
    if profile.budget:
        view["budget"] = {"amount": profile.budget, "remaining": profile.budget - total,
                          "over_budget": total > profile.budget}
    if restaurant is not None:
        loc = _location(profile, restaurant, _centroids(conn))
        prep = max(d["prep_minutes"] for d in items)
        view["restaurant"] = {"id": restaurant["id"], "name": safety.sanitize_text(restaurant["name"]),
                              "city": restaurant["city"], "is_open": bool(restaurant["is_open"])}
        view["distance_km"] = loc["distance_km"]
        view["eta_minutes"] = geo.eta_minutes(prep, loc["km"])
        view["warnings"] = list(loc["warnings"])
        if view["budget"] and view["budget"]["over_budget"]:
            view["warnings"].append(f"Total ₹{total} is over your budget of ₹{profile.budget}.")
        view["problems"] = _problems(profile, restaurant, items, loc)
    return _with_note(profile, view)


def view_cart(conn, user_id: int) -> dict:
    return _cart_view(conn, user_id, get_profile(conn, user_id))


def add_to_cart(conn, user_id: int, dish_id: str, quantity: int = 1) -> dict:
    profile = get_profile(conn, user_id)
    try:
        quantity = int(quantity)
    except (TypeError, ValueError):
        raise TwiggyError("invalid_quantity", "Quantity must be a whole number.")
    if quantity < 1:
        raise TwiggyError("invalid_quantity", "Quantity must be at least 1.")

    row = conn.execute("SELECT * FROM dishes WHERE id = ?", (dish_id,)).fetchone()
    if row is None:
        raise TwiggyError("dish_not_found", f"No dish with id {dish_id!r}.")
    dish = _dish_from_row(row)
    restaurant = conn.execute("SELECT * FROM restaurants WHERE id = ?", (dish["restaurant_id"],)).fetchone()

    # 1. guardrails, in code: nothing the model says can get past these
    why = safety.dish_violations(dish, profile)
    if why:
        raise TwiggyError(conflict_code(why), f"{dish['name']} ({dish_id}) can't be added: {', '.join(why)}.")
    if not safety.restaurant_accepts_orders(restaurant):
        raise TwiggyError("restaurant_closed",
                          f"{safety.sanitize_text(restaurant['name'])} is closed and cannot take orders.")
    loc = _location(profile, restaurant, _centroids(conn))
    if loc["too_far"]:
        raise TwiggyError("too_far", f"{safety.sanitize_text(restaurant['name'])} is {loc['distance_km']} km from "
                                     f"your delivery point; we deliver up to {config.MAX_DELIVERY_KM:g} km.")

    # 2. one restaurant per cart
    items, current = _load_cart(conn, user_id)
    if current is not None and current["id"] != restaurant["id"]:
        raise TwiggyError("different_restaurant",
                          f"Your cart has dishes from {safety.sanitize_text(current['name'])}. "
                          "Clear the cart first to order from a different restaurant.")

    existing = next((d["quantity"] for d in items if d["id"] == dish_id), 0)
    if existing + quantity > config.MAX_QTY_PER_DISH:
        raise TwiggyError("quantity_too_large", f"At most {config.MAX_QTY_PER_DISH} of one dish per order.")
    with _tx(conn):
        conn.execute(
            "INSERT INTO cart_items (user_id, dish_id, quantity) VALUES (?,?,?) "
            "ON CONFLICT(user_id, dish_id) DO UPDATE SET quantity = quantity + excluded.quantity",
            (user_id, dish_id, quantity))
    return _cart_view(conn, user_id, profile)


def remove_from_cart(conn, user_id: int, dish_id: str, quantity: int | None = None) -> dict:
    """Remove some or all of one dish. Used by the web app's cart panel."""
    profile = get_profile(conn, user_id)
    with _tx(conn):
        row = conn.execute("SELECT quantity FROM cart_items WHERE user_id=? AND dish_id=?",
                           (user_id, dish_id)).fetchone()
        if row is None:
            raise TwiggyError("not_in_cart", f"{dish_id} is not in your cart.")
        if quantity is None or int(quantity) >= row["quantity"]:
            conn.execute("DELETE FROM cart_items WHERE user_id=? AND dish_id=?", (user_id, dish_id))
        else:
            conn.execute("UPDATE cart_items SET quantity = quantity - ? WHERE user_id=? AND dish_id=?",
                         (int(quantity), user_id, dish_id))
    return _cart_view(conn, user_id, profile)


def clear_cart(conn, user_id: int) -> dict:
    profile = get_profile(conn, user_id)
    with _tx(conn):
        conn.execute("DELETE FROM cart_items WHERE user_id = ?", (user_id,))
    return _cart_view(conn, user_id, profile)


# ----------------------------------------------------------------- preview

def _hash_id(confirmation_id: str) -> str:
    return hashlib.sha256(confirmation_id.encode()).hexdigest()


def preview_order(conn, user_id: int, now: datetime | None = None) -> dict:
    """Check the cart, show the exact order, and mint the ONLY key that can place it.

    The confirmation_id is random, valid for 10 minutes, single use, tied to this user and
    to a hash of this exact cart, and every earlier preview of this user stops working.
    """
    now = _utc(now)
    profile = get_profile(conn, user_id)
    items, restaurant = _load_cart(conn, user_id)
    if not items:
        raise TwiggyError("cart_empty", "Your cart is empty. Add something first.")
    loc = _location(profile, restaurant, _centroids(conn))
    problems = _problems(profile, restaurant, items, loc)
    if problems:
        raise TwiggyError(problems[0]["code"], problems[0]["message"])

    total = _total(items)
    cart_hash = _cart_hash(user_id, restaurant["id"], items)
    confirmation_id = "cf_" + secrets.token_urlsafe(24)
    expires = now + timedelta(minutes=config.CONFIRMATION_TTL_MINUTES)
    with _tx(conn):
        conn.execute("UPDATE previews SET superseded_at = ? "
                     "WHERE user_id = ? AND used_at IS NULL AND superseded_at IS NULL", (_iso(now), user_id))
        conn.execute("INSERT INTO previews (confirmation_hash, user_id, cart_hash, total, created_at, expires_at) "
                     "VALUES (?,?,?,?,?,?)",
                     (_hash_id(confirmation_id), user_id, cart_hash, total, _iso(now), _iso(expires)))

    prep = max(d["prep_minutes"] for d in items)
    view = _cart_view(conn, user_id, profile)
    out = {
        "confirmation_id": confirmation_id,
        "expires_at": _iso(expires),
        "expires_in_minutes": config.CONFIRMATION_TTL_MINUTES,
        "restaurant": view["restaurant"],
        "items": view["items"],
        "total": total,
        "eta_minutes": geo.eta_minutes(prep, loc["km"]),
        "delivery_address": profile.address or (f"{profile.city} (city centre)" if profile.city else "not set"),
        "warnings": view["warnings"],
        "requires_high_value_ack": total > config.HIGH_VALUE_LIMIT,
        "next_step": ("Show this summary to the user and wait for an explicit yes before calling place_order."
                      + (f" The total is above ₹{config.HIGH_VALUE_LIMIT}: ask again, and only if they agree "
                         "again call place_order with high_value_ack=true." if total > config.HIGH_VALUE_LIMIT else "")),
    }
    if view["budget"]:
        out["budget"] = view["budget"]
    return _with_note(profile, out)


# ------------------------------------------------------------------ place

def place_order(conn, user_id: int, confirmation_id: str, high_value_ack: bool = False,
                user_confirmed: bool = True, now: datetime | None = None) -> dict:
    """Place the order the user saw in preview_order. Needs only the confirmation_id.

    Everything is re-checked NOW (profile, cart, restaurant open, distance), because the
    world may have changed since the preview. A failed check does not use up the id.
    `user_confirmed` is optional and defaults to true; it exists only so a caller can say "no".
    """
    now = _utc(now)
    if user_confirmed is False:
        raise TwiggyError("not_confirmed", "The user has not confirmed this order.")
    if not confirmation_id or not isinstance(confirmation_id, str):
        raise TwiggyError("invalid_confirmation", "A confirmation_id from preview_order is required.")

    p = conn.execute("SELECT * FROM previews WHERE confirmation_hash = ?",
                     (_hash_id(confirmation_id.strip()),)).fetchone()
    # Someone else's id looks exactly like an unknown id: we never reveal that it exists.
    if p is None or p["user_id"] != user_id:
        raise TwiggyError("invalid_confirmation", "That confirmation_id is not valid. Preview the order again.")
    if p["used_at"] is not None:
        raise TwiggyError("confirmation_used", "That confirmation_id was already used. Check your orders.")
    if p["superseded_at"] is not None:
        raise TwiggyError("confirmation_superseded",
                          "A newer preview replaced that confirmation_id. Use the latest preview.")
    if now >= datetime.fromisoformat(p["expires_at"]):
        raise TwiggyError("confirmation_expired", "That confirmation_id expired. Preview the order again.")

    profile = get_profile(conn, user_id)
    items, restaurant = _load_cart(conn, user_id)
    if not items or _cart_hash(user_id, restaurant["id"], items) != p["cart_hash"]:
        raise TwiggyError("cart_changed", "Your cart changed after the preview. Preview the order again.")
    loc = _location(profile, restaurant, _centroids(conn))
    problems = _problems(profile, restaurant, items, loc)
    if problems:
        raise TwiggyError(problems[0]["code"], problems[0]["message"])

    total = _total(items)
    if total != p["total"]:
        raise TwiggyError("cart_changed", "Prices changed after the preview. Preview the order again.")
    if total > config.HIGH_VALUE_LIMIT and high_value_ack is not True:
        raise TwiggyError("high_value_ack_required",
                          f"This order is ₹{total}, above ₹{config.HIGH_VALUE_LIMIT}. Ask the user to confirm "
                          "this large amount again, then call place_order with high_value_ack=true.")

    prep = max(d["prep_minutes"] for d in items)
    travel = geo.travel_minutes(loc["km"])
    with _tx(conn):
        # The single-use lock: this UPDATE succeeds for exactly one caller.
        used = conn.execute("UPDATE previews SET used_at = ? WHERE id = ? AND used_at IS NULL "
                            "AND superseded_at IS NULL", (_iso(now), p["id"]))
        if used.rowcount != 1:
            raise TwiggyError("confirmation_used", "That confirmation_id was already used.")
        order_id = _new_order_id(conn)
        conn.execute(
            "INSERT INTO orders (id, user_id, restaurant_id, total, prep_minutes, travel_minutes, eta_minutes, "
            "placed_at, address, high_value_ack) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (order_id, user_id, restaurant["id"], total, prep, travel, prep + travel, _iso(now),
             profile.address or profile.city, int(total > config.HIGH_VALUE_LIMIT)))
        conn.executemany("INSERT INTO order_items (order_id, dish_id, name, unit_price, quantity) VALUES (?,?,?,?,?)",
                         [(order_id, d["id"], d["name"], d["price"], d["quantity"]) for d in items])
        conn.execute("DELETE FROM cart_items WHERE user_id = ?", (user_id,))
    return track_order(conn, user_id, order_id, now)


def _new_order_id(conn) -> str:
    while True:
        oid = "TW" + secrets.token_hex(4).upper()
        if conn.execute("SELECT 1 FROM orders WHERE id = ?", (oid,)).fetchone() is None:
            return oid


# ------------------------------------------------------------ track / cancel

def _stage_minutes(prep: int, eta: int) -> dict:
    """Minute (since placing) at which each stage begins. Pure arithmetic, no worker needed."""
    ofd = max(prep, config.PREPARE_AFTER_MIN + 1)
    return {"PLACED": 0, "ACCEPTED": config.ACCEPT_AFTER_MIN, "PREPARING": config.PREPARE_AFTER_MIN,
            "OUT_FOR_DELIVERY": ofd, "DELIVERED": max(eta, ofd + 1)}


def _order_view(conn, o, now: datetime) -> dict:
    placed = datetime.fromisoformat(o["placed_at"])
    speed = config.SIM_SPEED     # demo clock: 60 means one real minute counts as an hour of order time
    minutes = max(0.0, (now - placed).total_seconds() / 60) * speed
    stages = _stage_minutes(o["prep_minutes"], o["eta_minutes"])
    status = "PLACED"
    for name in STATUSES:
        if minutes >= stages[name]:
            status = name
    cancelled = o["cancelled_at"] is not None
    if cancelled:
        status = "CANCELLED"
    restaurant = conn.execute("SELECT id, name FROM restaurants WHERE id = ?", (o["restaurant_id"],)).fetchone()
    items = [dict(r) for r in conn.execute(
        "SELECT dish_id, name, unit_price, quantity FROM order_items WHERE order_id = ?", (o["id"],))]
    return {
        "order_id": o["id"], "status": status,
        "restaurant": {"id": restaurant["id"], "name": safety.sanitize_text(restaurant["name"])},
        "items": [{**i, "line_total": i["unit_price"] * i["quantity"]} for i in items],
        "total": o["total"], "placed_at": o["placed_at"],
        "eta_minutes": o["eta_minutes"],
        "eta_at": _iso(placed + timedelta(minutes=o["eta_minutes"] / speed)),   # real clock time
        "sim_speed": speed,
        "minutes_since_placed": round(minutes, 1),                                # order time, already scaled
        "minutes_remaining": 0 if cancelled else max(0, math.ceil(o["eta_minutes"] - minutes)),
        "can_cancel": (not cancelled) and status in ("PLACED", "ACCEPTED"),
        "cancelled_at": o["cancelled_at"],
        "delivery_address": o["address"],
        "timeline": [{"status": s, "starts_at_minute": stages[s], "reached": minutes >= stages[s] and not cancelled}
                     for s in STATUSES],
    }


def _own_order(conn, user_id: int, order_id: str):
    o = conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?", (order_id, user_id)).fetchone()
    if o is None:  # same answer for "does not exist" and "belongs to someone else"
        raise TwiggyError("order_not_found", f"No order {order_id!r} on your account.")
    return o


def track_order(conn, user_id: int, order_id: str, now: datetime | None = None) -> dict:
    return _order_view(conn, _own_order(conn, user_id, order_id), _utc(now))


def list_orders(conn, user_id: int, limit: int = 20, now: datetime | None = None) -> list[dict]:
    rows = conn.execute("SELECT * FROM orders WHERE user_id = ? ORDER BY placed_at DESC, id LIMIT ?",
                        (user_id, max(1, min(int(limit), 100)))).fetchall()
    return [_order_view(conn, o, _utc(now)) for o in rows]


def usual_orders(conn, user_id: int, limit: int = 3) -> dict:
    """What this user keeps ordering ("your usual"), from their own past orders. Cancelled orders do not count.

    An order is "the same" when it has the same restaurant and the same dishes and quantities.
    Reading history never orders anything: the agent must still add items (safety rules apply again) and ask.
    """
    orders = conn.execute("SELECT id, restaurant_id, total, placed_at FROM orders "
                          "WHERE user_id = ? AND cancelled_at IS NULL ORDER BY placed_at", (user_id,)).fetchall()
    groups: dict[tuple, dict] = {}
    dish_totals: dict[str, dict] = {}
    for o in orders:
        items = conn.execute("SELECT dish_id, name, unit_price, quantity FROM order_items WHERE order_id = ? "
                             "ORDER BY dish_id", (o["id"],)).fetchall()
        key = (o["restaurant_id"], tuple((i["dish_id"], i["quantity"]) for i in items))
        g = groups.setdefault(key, {"restaurant_id": o["restaurant_id"], "times_ordered": 0, "last_ordered_at": None,
                                    "items": [{"dish_id": i["dish_id"], "name": i["name"], "quantity": i["quantity"],
                                               "unit_price": i["unit_price"]} for i in items]})
        g["times_ordered"] += 1
        g["last_ordered_at"] = o["placed_at"]
        for i in items:
            d = dish_totals.setdefault(i["dish_id"], {"dish_id": i["dish_id"], "name": i["name"], "times": 0,
                                                       "restaurant_id": o["restaurant_id"]})
            d["times"] += i["quantity"]
    ranked = sorted(groups.values(), key=lambda g: (-g["times_ordered"], g["last_ordered_at"]), reverse=False)
    ranked.sort(key=lambda g: (g["times_ordered"], g["last_ordered_at"]), reverse=True)
    names = {r["id"]: safety.sanitize_text(r["name"]) for r in conn.execute("SELECT id, name FROM restaurants")}
    for g in ranked:
        g["restaurant"] = {"id": g["restaurant_id"], "name": names.get(g["restaurant_id"], g["restaurant_id"])}
        del g["restaurant_id"]
        g["total_then"] = sum(i["unit_price"] * i["quantity"] for i in g["items"])
    favourites = sorted(dish_totals.values(), key=lambda d: (-d["times"], d["name"]))[:5]
    return {"orders_considered": len(orders), "usual": ranked[:limit], "favourite_dishes": favourites,
            "note": "History only. Add items with add_to_cart (safety rules apply again) and ask before ordering."}


def cancel_order(conn, user_id: int, order_id: str, now: datetime | None = None) -> dict:
    now = _utc(now)
    with _tx(conn):
        o = _own_order(conn, user_id, order_id)
        view = _order_view(conn, o, now)
        if view["status"] == "CANCELLED":
            raise TwiggyError("already_cancelled", f"Order {order_id} is already cancelled.")
        if not view["can_cancel"]:
            raise TwiggyError("cannot_cancel", f"Order {order_id} is already {view['status']}; "
                                               "orders can only be cancelled before preparation starts.")
        conn.execute("UPDATE orders SET cancelled_at = ? WHERE id = ?", (_iso(now), order_id))
    return track_order(conn, user_id, order_id, now)
