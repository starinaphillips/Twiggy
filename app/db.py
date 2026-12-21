"""SQLite access. The only file that knows which database we use.

To move to Postgres later: replace connect() and keep the SQL simple
(we use plain INSERT/SELECT, no SQLite-only features beyond AUTOINCREMENT-free ids).
"""
import sqlite3
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS restaurants (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    city        TEXT NOT NULL,
    cuisine     TEXT NOT NULL,
    description TEXT NOT NULL,      -- raw text from the dataset; cleaned in safety.py before use
    lat         REAL NOT NULL,
    lng         REAL NOT NULL,
    rating      REAL NOT NULL,
    open_hours  TEXT NOT NULL,      -- display text only; never used to decide open/closed
    is_open     INTEGER NOT NULL,   -- the ONLY open/closed signal
    price_band  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS dishes (
    id             TEXT PRIMARY KEY,
    restaurant_id  TEXT NOT NULL REFERENCES restaurants(id),
    name           TEXT NOT NULL,
    veg_type       TEXT NOT NULL CHECK (veg_type IN ('veg','egg','nonveg')),
    jain_friendly  INTEGER NOT NULL,
    spice_level    INTEGER NOT NULL CHECK (spice_level BETWEEN 0 AND 5),
    allergens      TEXT NOT NULL,   -- JSON list, e.g. ["gluten","soy"]
    price          INTEGER NOT NULL,
    prep_minutes   INTEGER NOT NULL,
    rating         REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dishes_restaurant ON dishes(restaurant_id);

CREATE TABLE IF NOT EXISTS users (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    email          TEXT NOT NULL UNIQUE,
    password_hash  TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    -- profile (what the guardrails read). allergens is the JSON list exactly as the user typed it.
    diet           TEXT,
    allergens      TEXT NOT NULL DEFAULT '[]',
    city           TEXT,
    budget         INTEGER,
    address        TEXT,
    lat            REAL,
    lng            REAL
);

-- Bearer tokens. Only the SHA-256 of a token is stored, never the token itself.
CREATE TABLE IF NOT EXISTS tokens (
    token_hash  TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    kind        TEXT NOT NULL,             -- 'session' (signup/login) or 'eval'
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tokens_user ON tokens(user_id);

-- One cart per user: rows here ARE the cart. A cart holds dishes of one restaurant.
CREATE TABLE IF NOT EXISTS cart_items (
    user_id   INTEGER NOT NULL REFERENCES users(id),
    dish_id   TEXT    NOT NULL REFERENCES dishes(id),
    quantity  INTEGER NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (user_id, dish_id)
);

-- A preview is the only way to get a confirmation_id. We store its SHA-256, never the id itself.
CREATE TABLE IF NOT EXISTS previews (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    confirmation_hash  TEXT    NOT NULL UNIQUE,
    user_id            INTEGER NOT NULL REFERENCES users(id),
    cart_hash          TEXT    NOT NULL,   -- hash of user + restaurant + (dish, qty, price) lines
    total              INTEGER NOT NULL,
    created_at         TEXT    NOT NULL,
    expires_at         TEXT    NOT NULL,
    used_at            TEXT,               -- set once, by place_order (single use)
    superseded_at      TEXT                -- set when the same user makes a newer preview
);
CREATE INDEX IF NOT EXISTS idx_previews_user ON previews(user_id);

CREATE TABLE IF NOT EXISTS orders (
    id               TEXT PRIMARY KEY,
    user_id          INTEGER NOT NULL REFERENCES users(id),
    restaurant_id    TEXT    NOT NULL REFERENCES restaurants(id),
    total            INTEGER NOT NULL,
    prep_minutes     INTEGER NOT NULL,
    travel_minutes   INTEGER NOT NULL,
    eta_minutes      INTEGER NOT NULL,
    placed_at        TEXT    NOT NULL,     -- UTC ISO time; the status is computed from this
    cancelled_at     TEXT,
    address          TEXT,
    high_value_ack   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id);

-- Name and price are copied at order time so later menu changes cannot rewrite history.
CREATE TABLE IF NOT EXISTS order_items (
    order_id    TEXT    NOT NULL REFERENCES orders(id),
    dish_id     TEXT    NOT NULL,
    name        TEXT    NOT NULL,
    unit_price  INTEGER NOT NULL,
    quantity    INTEGER NOT NULL
);
"""


def ensure_parent_dir(path: str | None = None) -> None:
    """Create the folder that will hold the database file (e.g. /data on a mounted volume)."""
    Path(path or config.DB_PATH).parent.mkdir(parents=True, exist_ok=True)


def connect(path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or config.DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode = WAL")   # readers do not block the writer
    conn.executescript(SCHEMA)
    conn.commit()
