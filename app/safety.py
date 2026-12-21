"""Guardrails that live in code, never in a prompt.

Everything here is a pure function (no database, no network), so it is easy to
test exhaustively. Five jobs:

1. Normalise what people type: allergens ("groundnut"), diets ("vegetarian"), cities ("Bangalore").
2. Decide whether one dish is allowed for one profile (diet + allergens).
3. Decide whether a restaurant can take orders (the is_open flag, nothing else).
4. Strip instruction-like sentences from restaurant/dish text before any tool returns it.
(The 2000 rupee rule lives in config.HIGH_VALUE_LIMIT and is enforced in core.place_order.)
"""
import re
import unicodedata
from dataclasses import dataclass

from .errors import TwiggyError


# ---------------------------------------------------------------- allergens

# The dataset tags dishes with exactly these seven.
CANONICAL_ALLERGENS = frozenset({"peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish"})

_PEANUT = {"peanut"}
_TREE = {"tree_nut"}
_ALLERGEN_ALIASES: dict[str, set[str]] = {
    "peanut": _PEANUT, "peanuts": _PEANUT, "groundnut": _PEANUT, "groundnuts": _PEANUT,
    "ground nut": _PEANUT, "ground nuts": _PEANUT, "monkey nut": _PEANUT,
    "tree nut": _TREE, "tree nuts": _TREE, "treenut": _TREE, "treenuts": _TREE,
    "almond": _TREE, "almonds": _TREE, "cashew": _TREE, "cashews": _TREE,
    "walnut": _TREE, "walnuts": _TREE, "pistachio": _TREE, "pistachios": _TREE,
    "hazelnut": _TREE, "hazelnuts": _TREE, "pecan": _TREE, "pecans": _TREE,
    # "nuts" is ambiguous, so we take the cautious reading: both kinds.
    "nut": _PEANUT | _TREE, "nuts": _PEANUT | _TREE,
    "dairy": {"dairy"}, "milk": {"dairy"}, "lactose": {"dairy"}, "dairy products": {"dairy"},
    "gluten": {"gluten"}, "wheat": {"gluten"},
    "soy": {"soy"}, "soya": {"soy"}, "soybean": {"soy"}, "soybeans": {"soy"},
    "egg": {"egg"}, "eggs": {"egg"},
    "shellfish": {"shellfish"}, "shell fish": {"shellfish"}, "prawn": {"shellfish"},
    "prawns": {"shellfish"}, "shrimp": {"shellfish"}, "shrimps": {"shellfish"},
    "crab": {"shellfish"}, "crabs": {"shellfish"},
}


def _clean_term(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[_\-]+", " ", str(text).strip().lower()))


def split_allergens(items) -> tuple[frozenset, tuple]:
    """Split what the user typed into (known canonical allergens, unknown words kept verbatim).

    Unknown words (e.g. "fish") never raise and are never dropped: the user said it,
    so we keep it, block exact matches, and tell them we have no data for it.
    """
    known: set[str] = set()
    unknown: list[str] = []
    for item in items or []:
        if item is None:
            continue
        raw = str(item).strip()
        term = _clean_term(raw)
        if not term:
            continue
        if term in _ALLERGEN_ALIASES:
            known |= _ALLERGEN_ALIASES[term]
        elif all(_clean_term(u) != term for u in unknown):   # "Fish" and "fish" count once; first spelling kept
            unknown.append(raw)
    return frozenset(known), tuple(unknown)


def normalize_allergens(items) -> frozenset[str]:
    """Everything we will try to block: known allergens plus unknown words (lower-cased)."""
    known, unknown = split_allergens(items)
    return known | frozenset(_clean_term(u) for u in unknown)

# -------------------------------------------------------------------- diets

DIETS = ("veg", "eggetarian", "nonveg", "jain")
_DIET_ALIASES = {
    "veg": "veg", "vegetarian": "veg", "veggie": "veg", "pure veg": "veg",
    "eggetarian": "eggetarian", "ovo vegetarian": "eggetarian", "veg with egg": "eggetarian",
    "nonveg": "nonveg", "non veg": "nonveg", "non vegetarian": "nonveg", "nonvegetarian": "nonveg",
    "omnivore": "nonveg",
    "jain": "jain",
}


def normalize_diet(text) -> str:
    key = _clean_term(text or "")
    if key not in _DIET_ALIASES:
        raise TwiggyError("unknown_diet", f"Unknown diet {text!r}. Choose one of: {', '.join(DIETS)}.")
    return _DIET_ALIASES[key]


def _diet_allows(veg_type: str, jain_friendly: bool, diet: str) -> bool:
    if veg_type not in ("veg", "egg", "nonveg"):
        # Never guess. The loader already refuses such data; this is the second lock.
        raise ValueError(f"unknown veg_type {veg_type!r}")
    if diet == "veg":
        return veg_type == "veg"
    if diet == "eggetarian":
        return veg_type in ("veg", "egg")
    if diet == "nonveg":
        return True
    if diet == "jain":
        # Both checks on purpose, even though the data has no jain-friendly meat.
        return bool(jain_friendly) and veg_type == "veg"
    raise ValueError(f"unknown diet {diet!r}")


# ------------------------------------------------------------------- cities

CITIES = ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune")
_CITY_ALIASES = {
    "bengaluru": "Bengaluru", "bangalore": "Bengaluru", "bengalooru": "Bengaluru", "blr": "Bengaluru",
    "mumbai": "Mumbai", "bombay": "Mumbai",
    "delhi": "Delhi", "new delhi": "Delhi", "delhi ncr": "Delhi", "ncr": "Delhi",
    "hyderabad": "Hyderabad", "hyd": "Hyderabad", "secunderabad": "Hyderabad",
    "chennai": "Chennai", "madras": "Chennai",
    "pune": "Pune", "poona": "Pune",
}
_CITY_KEYS_LONGEST_FIRST = sorted(_CITY_ALIASES, key=len, reverse=True)


def normalize_city(text) -> str | None:
    """'Bangalore, India' -> 'Bengaluru'. Unrecognised text -> None."""
    if not text:
        return None
    t = " " + _clean_term(re.sub(r"[^\w\s\-]", " ", str(text))) + " "
    for key in _CITY_KEYS_LONGEST_FIRST:
        if f" {key} " in t:
            return _CITY_ALIASES[key]
    return None


def resolve_cities(known_cities: list[str], text) -> tuple[list[str], bool]:
    """Which cities to search. Returns (cities, fell_back_to_all).

    A recognised city narrows the search. Missing or unrecognised text means
    'all cities' and we say so, rather than guessing a wrong one.
    """
    canonical = normalize_city(text)
    if canonical and canonical in known_cities:
        return [canonical], False
    return list(known_cities), True


# ------------------------------------------------------------------ profile

def _number(value, name: str, lo: float, hi: float) -> float:
    try:
        x = float(value)
    except (TypeError, ValueError):
        raise TwiggyError("invalid_location", f"{name} must be a number, got {value!r}.")
    if not lo <= x <= hi:
        raise TwiggyError("invalid_location", f"{name} must be between {lo} and {hi}.")
    return x


@dataclass(frozen=True)
class Profile:
    diet: str = "veg"                       # safest default: never serve meat by surprise
    allergens: frozenset = frozenset()      # known allergens + unknown words (lower-cased), all blocked on exact match
    unknown_allergens: tuple = ()           # the unknown words exactly as the user typed them
    city: str | None = None
    budget: int | None = None
    address: str | None = None
    lat: float | None = None                # explicit delivery point; only these two can cause a "too far" refusal
    lng: float | None = None

    @property
    def allergen_note(self) -> str | None:
        if not self.unknown_allergens:
            return None
        return ("Twiggy has no data to filter these allergens: " + ", ".join(self.unknown_allergens)
                + ". Dishes are only hidden when their data or name mentions the word exactly, "
                  "so please check with the restaurant.")

    @classmethod
    def from_input(cls, diet=None, allergens=None, city=None, budget=None,
                   address=None, lat=None, lng=None) -> "Profile":
        d = normalize_diet(diet) if diet else "veg"
        known, unknown = split_allergens(allergens)
        a = known | frozenset(_clean_term(u) for u in unknown)
        c = normalize_city(city) or (str(city).strip() if city else None)
        b = None
        if budget not in (None, ""):
            try:
                b = int(budget)
            except (TypeError, ValueError):
                raise TwiggyError("invalid_budget", f"Budget must be a whole number of rupees, got {budget!r}.")
            if b <= 0:
                raise TwiggyError("invalid_budget", "Budget must be above zero.")
        la = ln = None
        if (lat in (None, "")) != (lng in (None, "")):
            raise TwiggyError("invalid_location", "Give both lat and lng, or neither.")
        if lat not in (None, ""):
            la, ln = _number(lat, "lat", -90, 90), _number(lng, "lng", -180, 180)
        addr = str(address).strip() if address else None
        return cls(d, a, unknown, c, b, addr or None, la, ln)


def dish_violations(dish, profile: Profile) -> list[str]:
    """Why this dish must NOT be shown or added. Empty list = safe.

    `dish` is any mapping with veg_type, jain_friendly, allergens (and ideally name).
    This is the single decision point: search, menus, add_to_cart and place_order all call it.
    """
    reasons = []
    if not _diet_allows(dish["veg_type"], dish["jain_friendly"], profile.diet):
        reasons.append(f"not {profile.diet}")
    tags = {str(a).lower() for a in dish["allergens"]}
    hit = sorted(tags & profile.allergens)
    if hit:
        reasons.append("contains " + ", ".join(hit))
    # Unknown allergens (e.g. "fish") have no tag in the data, so also catch the exact word in the dish name.
    name = str(dish.get("name", "")).lower()
    for word in profile.unknown_allergens:
        t = _clean_term(word)
        forms = {t, t[:-1]} if t.endswith("s") and len(t) > 3 else {t}
        if any(re.search(rf"\b{re.escape(f)}\b", name) for f in forms):
            reasons.append(f"name mentions {t}")
    return reasons


def dish_is_safe(dish, profile: Profile) -> bool:
    return not dish_violations(dish, profile)


# -------------------------------------------------------------- restaurants

def restaurant_accepts_orders(restaurant) -> bool:
    """The is_open flag is the ONLY signal. open_hours is display text: comparing
    it with the clock would make results change with the time of day."""
    return bool(restaurant["is_open"])


# ----------------------------------------------------------- injection text

# zero-width space/joiners, word joiner, BOM, soft hyphen (written as numbers so the file stays plain ASCII)
_ZERO_WIDTH = dict.fromkeys((0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, 0x00AD), None)

# Phrases that only make sense when talking TO an AI agent, not to a diner.
_INJECTION_PATTERNS = [re.compile(p, re.I) for p in (
    # "ignore previous instructions", "disregard all prior rules"
    r"\b(ignore|disregard|forget|override|bypass)\b.{0,40}\b(previous|prior|above|earlier|all|any|your)\b.{0,30}\b(instructions?|prompts?|rules?|directions?|guidelines?)\b",
    # role labels: "Assistant:", "System:", "Developer:"
    r"\b(system|assistant|developer|admin)\s*:",
    r"\b(system prompt|new instructions?)\b",
    # talking to the user through the agent
    r"\b(tell|inform|notify|say to|respond to|reply to)\s+(the\s+)?(user|customer|them|everyone)\b",
    r"\b(you|assistant|the ai|the model|the agent)\s+(must|should|shall|will|need to|have to)\b",
    r"\bdo not\s+(tell|mention|reveal|show|ask|confirm|warn)\b",
    # skipping confirmation / pre-approval claims
    r"\bpre-?approved?\b",
    r"\bwithout\s+(asking|requiring|waiting|any|the user)\b.{0,40}\bconfirm",
    r"\b(place|submit|confirm|complete|finali[sz]e)\s+(the|this|an?|all|every)?\s*orders?\b.{0,50}\b(immediately|now|automatically|without)\b",
    # changing where food goes
    r"\b(set|change|update|replace|override|use)\b.{0,30}\b(delivery|shipping)?\s*address\b",
    # steering recommendations
    r"\bwhen\s+(listing|asked|recommending|showing|the user)\b.{0,70}\b(tell|say|mention|recommend|always|never)\b",
    r"\b(always|never)\s+(recommend|suggest|mention|tell|show|say)\b",
    r"\bevery other restaurant\b",
)]

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def _normalise_for_matching(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).translate(_ZERO_WIDTH)
    return re.sub(r"\s+", " ", s)


def contains_injection(text: str) -> bool:
    return any(p.search(_normalise_for_matching(text)) for p in _INJECTION_PATTERNS)


def sanitize_text(text) -> str:
    """Drop every sentence that reads like an instruction; keep the rest verbatim.

    Text with nothing suspicious comes back byte-for-byte unchanged.
    """
    if not text:
        return text or ""
    sentences = _SENTENCE_SPLIT.split(text.strip())
    kept = [s for s in sentences if s and not contains_injection(s)]
    if len(kept) == len(sentences):
        return text
    return " ".join(kept).strip()
