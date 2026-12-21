"""SQLite access. The only file that knows which database we use.

To move to Postgres later: replace connect() and keep the SQL simple
(we use plain INSERT/SELECT, no SQLite-only features beyond AUTOINCREMENT-free ids).
"""
import sqlite3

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
    created_at     TEXT NOT NULL
);
"""


def connect(path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or config.DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()
