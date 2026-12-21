import json
import shutil

import pytest
from fastapi.testclient import TestClient

from app import catalog, config, db


def test_counts(conn):
    assert conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0] == 120
    assert conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0] == 3000


def test_exactly_nine_restaurants_are_closed(conn):
    closed = [r["id"] for r in conn.execute("SELECT id FROM restaurants WHERE is_open = 0 ORDER BY id")]
    assert closed == ["R013", "R026", "R039", "R052", "R065", "R078", "R091", "R104", "R117"]


def test_known_ids_exist(conn):
    r = conn.execute("SELECT * FROM restaurants WHERE id='R001'").fetchone()
    d = conn.execute("SELECT * FROM dishes WHERE id='D0001'").fetchone()
    assert r["name"] == "Chaat Hub 1" and r["is_open"] == 1
    assert d["restaurant_id"] == "R001" and d["price"] == 343


def test_every_dish_belongs_to_a_restaurant_and_25_each(conn):
    counts = [row[0] for row in conn.execute("SELECT COUNT(*) FROM dishes GROUP BY restaurant_id")]
    assert len(counts) == 120 and set(counts) == {25}


def test_loading_twice_is_idempotent(conn):
    catalog.load_catalog(conn)
    assert conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0] == 3000


def test_spice_scale_is_0_to_5(conn):
    lo, hi = conn.execute("SELECT MIN(spice_level), MAX(spice_level) FROM dishes").fetchone()
    assert (lo, hi) == (0, 5)


def _copy_data(tmp_path):
    shutil.copytree(config.DATA_DIR, tmp_path / "raw")
    return tmp_path / "raw"


def test_unknown_veg_type_raises_instead_of_defaulting_to_veg(conn, tmp_path):
    raw = _copy_data(tmp_path)
    dishes = json.loads((raw / "dishes.json").read_text(encoding="utf-8"))
    dishes[0]["veg_type"] = "vegan"
    (raw / "dishes.json").write_text(json.dumps(dishes), encoding="utf-8")
    with pytest.raises(catalog.CatalogError, match="veg_type"):
        catalog.load_catalog(conn, raw)


def test_bad_allergen_and_bad_is_open_raise(conn, tmp_path):
    raw = _copy_data(tmp_path)
    dishes = json.loads((raw / "dishes.json").read_text(encoding="utf-8"))
    dishes[0]["allergens"] = ["kryptonite"]
    (raw / "dishes.json").write_text(json.dumps(dishes), encoding="utf-8")
    with pytest.raises(catalog.CatalogError, match="allergens"):
        catalog.load_catalog(conn, raw)

    raw2 = tmp_path / "raw2"
    shutil.copytree(config.DATA_DIR, raw2)
    rs = json.loads((raw2 / "restaurants.json").read_text(encoding="utf-8"))
    rs[0]["is_open"] = "yes"
    (raw2 / "restaurants.json").write_text(json.dumps(rs), encoding="utf-8")
    with pytest.raises(catalog.CatalogError, match="is_open"):
        catalog.load_catalog(conn, raw2)


def test_health_endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "app.db"))
    from app.main import app
    with TestClient(app) as client:
        body = client.get("/health").json()
    assert body == {"status": "ok", "restaurants": 120, "dishes": 3000}
