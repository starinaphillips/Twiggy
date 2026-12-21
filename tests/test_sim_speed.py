"""SIM_SPEED speeds up the order lifecycle for demos. It must never touch confirmation expiry."""
from datetime import datetime, timedelta, timezone

import pytest

from app import config, core
from tests.helpers import T0, code, mk


def placed(conn, u):
    core.add_to_cart(conn, u, "D0001")
    cid = core.preview_order(conn, u, now=T0)["confirmation_id"]
    return core.place_order(conn, u, cid, now=T0)


def test_default_speed_is_one():
    assert config.SIM_SPEED == 1.0


@pytest.mark.parametrize("raw,ok", [("1", True), ("60", True), ("0.5", True), ("0", False), ("-3", False),
                                    ("fast", False), ("", False), ("inf", False), ("nan", False)])
def test_sim_speed_parsing(raw, ok):
    if ok:
        assert config._parse_speed(raw) == float(raw)
    else:
        with pytest.raises(ValueError):
            config._parse_speed(raw)


def test_speed_60_makes_a_real_minute_worth_an_hour(conn, monkeypatch):
    monkeypatch.setattr(config, "SIM_SPEED", 60.0)
    u = mk(conn)
    o = placed(conn, u)
    # at speed 60, ONE REAL SECOND = ONE ORDER MINUTE
    at = lambda seconds: core.track_order(conn, u, o["order_id"], now=T0 + timedelta(seconds=seconds))
    assert at(0)["status"] == "PLACED"
    assert at(0.5)["status"] == "PLACED"            # half an order-minute
    assert at(1)["status"] == "ACCEPTED" and at(1)["minutes_since_placed"] == 1.0
    assert at(3)["status"] == "PREPARING"
    assert at(10)["status"] == "OUT_FOR_DELIVERY"   # D0001 takes 10 minutes to prepare
    eta = o["eta_minutes"]                          # order minutes == real seconds here
    assert at(eta - 1)["status"] == "OUT_FOR_DELIVERY"
    assert at(eta)["status"] == "DELIVERED"
    assert at(0)["sim_speed"] == 60.0


def test_eta_at_is_real_clock_time_so_the_ui_countdown_is_short(conn, monkeypatch):
    monkeypatch.setattr(config, "SIM_SPEED", 60.0)
    u = mk(conn)
    o = placed(conn, u)
    eta_at = datetime.fromisoformat(o["eta_at"])
    assert eta_at - T0 == timedelta(minutes=o["eta_minutes"] / 60)     # an order of ~30 minutes arrives in ~30 seconds


def test_slow_speed_stretches_the_cancel_window(conn, monkeypatch):
    monkeypatch.setattr(config, "SIM_SPEED", 0.1)
    u = mk(conn)
    o = placed(conn, u)
    real_minutes_later = T0 + timedelta(minutes=20)                    # = 2 order minutes: still ACCEPTED
    assert core.track_order(conn, u, o["order_id"], now=real_minutes_later)["can_cancel"] is True
    assert core.cancel_order(conn, u, o["order_id"], now=real_minutes_later)["status"] == "CANCELLED"


def test_confirmation_expiry_ignores_sim_speed(conn, monkeypatch):
    monkeypatch.setattr(config, "SIM_SPEED", 1000.0)
    u = mk(conn)
    core.add_to_cart(conn, u, "D0001")
    cid = core.preview_order(conn, u, now=T0)["confirmation_id"]
    assert code(core.place_order, conn, u, cid, now=T0 + timedelta(minutes=10)) == "confirmation_expired"
    cid2 = core.preview_order(conn, u, now=T0)["confirmation_id"]
    assert core.place_order(conn, u, cid2, now=T0 + timedelta(minutes=9, seconds=59))["status"] == "PLACED"

    monkeypatch.setattr(config, "SIM_SPEED", 0.001)                    # and a very slow clock does not extend it
    core.add_to_cart(conn, u, "D0001")
    cid3 = core.preview_order(conn, u, now=T0)["confirmation_id"]
    assert code(core.place_order, conn, u, cid3, now=T0 + timedelta(minutes=10)) == "confirmation_expired"


def test_expiry_stored_in_the_database_is_always_ten_real_minutes(conn, monkeypatch):
    monkeypatch.setattr(config, "SIM_SPEED", 500.0)
    u = mk(conn)
    core.add_to_cart(conn, u, "D0001")
    pv = core.preview_order(conn, u, now=T0)
    assert datetime.fromisoformat(pv["expires_at"]) - T0 == timedelta(minutes=10)


def test_sim_speed_over_http_is_reported(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(config, "SIM_SPEED", 120.0)
    from app.main import app
    with TestClient(app) as c:
        h = {"Authorization": "Bearer " + c.post("/api/eval/token", json={"diet": "nonveg", "city": "Bengaluru"}).json()["token"]}
        c.post("/api/cart/items", json={"dish_id": "D0001"}, headers=h)
        cid = c.post("/api/orders/preview", headers=h).json()["confirmation_id"]
        o = c.post("/api/orders", json={"confirmation_id": cid}, headers=h).json()
        assert o["sim_speed"] == 120.0
