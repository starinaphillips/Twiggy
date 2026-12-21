"""Load the restaurant and dish dataset into the database.

Strict on purpose: bad data raises at load time instead of silently
becoming "veg" or "no allergens" and leaking into a user's cart.
"""
import json
from pathlib import Path

from . import config

VEG_TYPES = {"veg", "egg", "nonveg"}
ALLERGENS = {"peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish"}


class CatalogError(ValueError):
    pass


def _read(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _check_restaurant(r: dict) -> tuple:
    if not isinstance(r.get("is_open"), bool):
        raise CatalogError(f"{r.get('id')}: is_open must be true/false, got {r.get('is_open')!r}")
    return (r["id"], r["name"], r["city"], r["cuisine"], r["description"],
            float(r["lat"]), float(r["lng"]), float(r["rating"]),
            r["open_hours"], int(r["is_open"]), int(r["price_band"]))


def _check_dish(d: dict, restaurant_ids: set[str]) -> tuple:
    did = d.get("id")
    if d.get("veg_type") not in VEG_TYPES:
        # Never guess. An unknown type could put meat in a vegetarian's cart.
        raise CatalogError(f"{did}: unknown veg_type {d.get('veg_type')!r}")
    if d["restaurant_id"] not in restaurant_ids:
        raise CatalogError(f"{did}: unknown restaurant {d['restaurant_id']!r}")
    allergens = d.get("allergens")
    if not isinstance(allergens, list) or not set(allergens) <= ALLERGENS:
        raise CatalogError(f"{did}: bad allergens {allergens!r}")
    if not isinstance(d.get("jain_friendly"), bool):
        raise CatalogError(f"{did}: jain_friendly must be true/false")
    if not 0 <= int(d["spice_level"]) <= 5:
        raise CatalogError(f"{did}: spice_level out of range")
    if int(d["price"]) <= 0:
        raise CatalogError(f"{did}: price must be positive")
    return (did, d["restaurant_id"], d["name"], d["veg_type"], int(d["jain_friendly"]),
            int(d["spice_level"]), json.dumps(sorted(allergens)), int(d["price"]),
            int(d["prep_minutes"]), float(d["rating"]))


def seed_if_empty(conn, data_dir: Path | None = None, force: bool = False) -> tuple[int, int, bool]:
    """Load the dataset only when the database has no restaurants yet. Returns (restaurants, dishes, seeded).

    A restart (or a new deploy) therefore never touches existing data, and users, carts and orders are
    never at risk. `force=True` (env TWIGGY_RESEED=1) reloads the dataset on purpose: it upserts by id and
    still keeps users and orders, because order items keep their own copy of names and prices.
    """
    existing = conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0]
    if existing and not force:
        dishes = conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0]
        return existing, dishes, False
    restaurants, dishes = load_catalog(conn, data_dir)
    return restaurants, dishes, True


def load_catalog(conn, data_dir: Path | None = None) -> tuple[int, int]:
    """Validate everything first, then write. Safe to call repeatedly."""
    data_dir = Path(data_dir or config.DATA_DIR)
    restaurants = _read(data_dir / "restaurants.json")
    dishes = _read(data_dir / "dishes.json")

    r_rows = [_check_restaurant(r) for r in restaurants]
    ids = {r["id"] for r in restaurants}
    d_rows = [_check_dish(d, ids) for d in dishes]

    with conn:  # one transaction
        conn.executemany("INSERT OR REPLACE INTO restaurants VALUES (?,?,?,?,?,?,?,?,?,?,?)", r_rows)
        conn.executemany("INSERT OR REPLACE INTO dishes VALUES (?,?,?,?,?,?,?,?,?,?)", d_rows)
    return len(r_rows), len(d_rows)
