"""HTTP-level tests: real requests through FastAPI, a real (temporary) database."""
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import config, ratelimit

PASSWORD = "correct horse battery"
_n = [0]


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    path = tmp_path_factory.mktemp("api") / "api.db"
    mp.setattr(config, "DB_PATH", str(path))
    from app.main import app
    with TestClient(app) as c:
        c.db_path = str(path)
        yield c
    mp.undo()


@pytest.fixture(autouse=True)
def fresh_limits():
    ratelimit.reset()
    yield
    ratelimit.reset()


def signup(client, **profile):
    _n[0] += 1
    r = client.post("/api/auth/signup", json={"email": f"person{_n[0]}@example.com", "password": PASSWORD, **profile})
    assert r.status_code == 201, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


def eval_user(client, **body):
    r = client.post("/api/eval/token", json=body)
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


def order_flow(client, h, dish="D0001", qty=1):
    assert client.post("/api/cart/items", json={"dish_id": dish, "quantity": qty}, headers=h).status_code == 200
    pv = client.post("/api/orders/preview", headers=h)
    assert pv.status_code == 200, pv.text
    return pv.json()


# ----------------------------------------------------------- signup / login

def test_signup_login_and_profile_roundtrip(client):
    r = client.post("/api/auth/signup", json={
        "email": "Ana@Example.com", "password": PASSWORD, "diet": "Vegetarian", "allergens": ["groundnut", "fish"],
        "city": "Bangalore", "budget": 400, "address": "12 MG Road", "lat": 12.97, "lng": 77.59})
    assert r.status_code == 201
    user = r.json()["user"]
    assert user["email"] == "ana@example.com" and user["diet"] == "veg" and user["city"] == "Bengaluru"
    assert user["known_allergens"] == ["peanut"] and user["unknown_allergens"] == ["fish"]
    assert user["allergens"] == ["groundnut", "fish"]            # stored as typed
    assert "no data" in user["allergen_note"]

    login = client.post("/api/auth/login", json={"email": "ANA@example.com", "password": PASSWORD})
    assert login.status_code == 200
    h = {"Authorization": "Bearer " + login.json()["token"]}
    assert client.get("/api/profile", headers=h).json()["address"] == "12 MG Road"


def test_wrong_password_and_unknown_email_look_identical(client):
    signup(client)
    bad_pw = client.post("/api/auth/login", json={"email": f"person{_n[0]}@example.com", "password": "nope-nope-nope"})
    no_user = client.post("/api/auth/login", json={"email": "ghost@example.com", "password": "nope-nope-nope"})
    assert bad_pw.status_code == no_user.status_code == 401
    assert bad_pw.json() == no_user.json() == {"error": "invalid_credentials", "message": "Wrong email or password."}


def test_signup_validation_errors_are_clear_json(client):
    assert client.post("/api/auth/signup", json={"email": "a@b.co", "password": "short"}).json()["error"] == "invalid_password"
    assert client.post("/api/auth/signup", json={"email": "nope", "password": PASSWORD}).json()["error"] == "invalid_email"
    r = client.post("/api/auth/signup", json={"password": PASSWORD})
    assert r.status_code == 422 and r.json()["error"] == "invalid_request" and "email" in r.json()["message"]
    dup = {"email": "dup@example.com", "password": PASSWORD}
    assert client.post("/api/auth/signup", json=dup).status_code == 201
    r = client.post("/api/auth/signup", json=dup)
    assert r.status_code == 409 and r.json()["error"] == "email_taken"


def test_bad_profile_at_signup_leaves_no_half_made_account(client):
    body = {"email": "half@example.com", "password": PASSWORD, "diet": "vegan"}
    assert client.post("/api/auth/signup", json=body).status_code == 422
    body["diet"] = "veg"
    assert client.post("/api/auth/signup", json=body).status_code == 201          # email was not burnt


def test_passwords_and_tokens_are_stored_only_as_hashes(client):
    h = signup(client, allergens=["fish"])
    token = h["Authorization"].split()[1]
    db = sqlite3.connect(client.db_path)
    pw = db.execute("SELECT password_hash FROM users WHERE email = ?", (f"person{_n[0]}@example.com",)).fetchone()[0]
    assert pw.startswith("scrypt$") and PASSWORD not in pw
    stored = [r[0] for r in db.execute("SELECT token_hash FROM tokens")]
    assert all(re.fullmatch(r"[0-9a-f]{64}", s) for s in stored)               # SHA-256 hex
    assert token not in stored
    dump = "\n".join(str(row) for t in ("users", "tokens") for row in db.execute(f"SELECT * FROM {t}"))
    assert token not in dump and PASSWORD not in dump
    db.close()


def test_logout_revokes_the_token(client):
    h = signup(client)
    assert client.get("/api/cart", headers=h).status_code == 200
    assert client.post("/api/auth/logout", headers=h).json() == {"ok": True}
    assert client.get("/api/cart", headers=h).status_code == 401


def test_expired_tokens_are_rejected(client):
    h = signup(client)
    db = sqlite3.connect(client.db_path)
    db.execute("UPDATE tokens SET expires_at = '2000-01-01T00:00:00+00:00'"); db.commit(); db.close()
    r = client.get("/api/cart", headers=h)
    assert r.status_code == 401 and "expired" in r.json()["message"]


# --------------------------------------------------------------------- 401s

PROTECTED = [
    ("GET", "/api/profile", None), ("PUT", "/api/profile", {}), ("POST", "/api/auth/logout", None),
    ("GET", "/api/restaurants/search", None), ("GET", "/api/restaurants/R001/menu", None),
    ("GET", "/api/cart", None), ("POST", "/api/cart/items", {"dish_id": "D0001"}),
    ("DELETE", "/api/cart/items/D0001", None), ("DELETE", "/api/cart", None),
    ("POST", "/api/orders/preview", None), ("POST", "/api/orders", {"confirmation_id": "cf_x"}),
    ("GET", "/api/orders", None), ("GET", "/api/orders/TW00000000", None), ("POST", "/api/orders/TW00000000/cancel", None),
]


@pytest.mark.parametrize("method,path,body", PROTECTED)
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nonsense"}, {"Authorization": "Bearer "},
                                     {"Authorization": "Basic dXNlcjpwdw=="}, {"Authorization": "tw_justthetoken"}])
def test_every_protected_route_answers_401_without_a_valid_token(client, method, path, body, headers):
    r = client.request(method, path, json=body, headers=headers)
    assert r.status_code == 401, (method, path, r.text)
    assert r.json()["error"] == "unauthorized" and r.headers["www-authenticate"] == "Bearer"


# ---------------------------------------------------------------- eval token

def test_eval_token_returns_exactly_a_token(client):
    r = client.post("/api/eval/token", json={"diet": "veg", "allergens": ["peanut"], "city": "Pune", "budget": 400})
    assert r.status_code == 200 and list(r.json()) == ["token"] and r.json()["token"].startswith("tw_")


def test_eval_token_accepts_fish_sesame_seeds_and_bangalore(client):
    h = eval_user(client, diet="veg", allergens=["fish", "sesame seeds", "peanut"], city="Bangalore", budget=300)
    p = client.get("/api/profile", headers=h).json()
    assert p["city"] == "Bengaluru" and p["budget"] == 300 and p["diet"] == "veg"
    assert p["allergens"] == ["fish", "sesame seeds", "peanut"]
    assert p["known_allergens"] == ["peanut"] and p["unknown_allergens"] == ["fish", "sesame seeds"]
    assert "fish" in p["allergen_note"] and "sesame seeds" in p["allergen_note"]


@pytest.mark.parametrize("body", [
    {"diet": "nonveg", "allergens": "fish, sesame seeds", "city": "Bangalore"},               # a string instead of a list
    {"diet": "jain", "allergens": [1, None, "", "  ", {"a": 1}, ["x"], "Ünïcödé 🥜"], "city": "Mars Colony 🚀 <script>"},
    {"diet": "veg", "allergens": ["x" * 5000] * 500, "city": "c" * 10000},                    # enormous
    {"diet": "vegan??", "budget": "lots"},                                                      # nonsense diet and budget
    {"allergens": 5, "city": 12345, "budget": True}, {"allergens": {"fish": True}}, {}, [], "text", None,
])
def test_eval_token_never_rejects_odd_input(client, body):
    r = client.post("/api/eval/token", json=body)
    assert r.status_code == 200 and r.json()["token"].startswith("tw_"), r.text
    h = {"Authorization": "Bearer " + r.json()["token"]}
    assert client.get("/api/profile", headers=h).status_code == 200            # and the user really works


def test_eval_token_with_no_body_at_all_works(client):
    assert client.post("/api/eval/token").status_code == 200


def test_eval_token_details_survive(client):
    h = eval_user(client, diet="jain", allergens="fish, Sesame Seeds", city="Mars Colony")
    p = client.get("/api/profile", headers=h).json()
    assert p["city"] == "Mars Colony" and p["diet"] == "jain" and p["unknown_allergens"] == ["fish", "Sesame Seeds"]
    big = eval_user(client, allergens=["x" * 5000] * 500, city="c" * 10000)
    q = client.get("/api/profile", headers=big).json()
    assert len(q["allergens"]) == 50 and len(q["allergens"][0]) == 100 and len(q["city"]) == 100   # capped, not rejected


def test_eval_tokens_make_fresh_independent_users(client):
    a, b = eval_user(client, allergens=["fish"]), eval_user(client, allergens=["fish"])
    assert a != b
    client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=a)
    assert client.get("/api/cart", headers=a).json()["item_count"] == 1
    assert client.get("/api/cart", headers=b).json()["item_count"] == 0
    assert client.get("/api/profile", headers=a).json()["email"] != client.get("/api/profile", headers=b).json()["email"]


def test_eval_users_cannot_log_in_with_a_password(client):
    h = eval_user(client)
    email = client.get("/api/profile", headers=h).json()["email"]
    assert email.endswith("@eval.twiggy.local")
    assert client.post("/api/auth/login", json={"email": email, "password": PASSWORD}).status_code == 401


def test_eval_user_with_fish_allergy_end_to_end_over_http(client):
    h = eval_user(client, diet="nonveg", allergens=["fish"], city="Delhi")
    r = client.post("/api/cart/items", json={"dish_id": "D0352"}, headers=h)          # D0352 = Fish Fry
    assert r.status_code == 422 and r.json()["error"] == "allergen_conflict"
    s = client.get("/api/restaurants/search", params={"q": "fry"}, headers=h).json()
    assert "fish" in s["profile_note"]
    assert all("fish" not in d["name"].lower() for x in s["results"] for d in x["matching_dishes"])
    menu = client.get("/api/restaurants/R015/menu", headers=h).json()
    assert all("fish" not in d["name"].lower() for d in menu["dishes"]) and menu["hidden_by_your_profile"] > 0


# ------------------------------------------------------------------ profile

def test_profile_update_changes_only_what_is_sent(client):
    h = signup(client, diet="nonveg", city="Mumbai", allergens=["milk"], budget=500)
    r = client.put("/api/profile", json={"address": "Flat 4, Bandra", "lat": 19.06, "lng": 72.83}, headers=h)
    assert r.status_code == 200
    p = r.json()
    assert p["address"] == "Flat 4, Bandra" and p["lat"] == 19.06 and p["city"] == "Mumbai" and p["budget"] == 500
    assert p["allergens"] == ["milk"] and p["diet"] == "nonveg"
    cleared = client.put("/api/profile", json={"budget": None, "allergens": []}, headers=h).json()
    assert cleared["budget"] is None and cleared["allergens"] == []


def test_profile_update_errors_are_clear_and_change_nothing(client):
    h = signup(client, diet="jain")
    assert client.put("/api/profile", json={"diet": "vegan"}, headers=h).json()["error"] == "unknown_diet"
    assert client.put("/api/profile", json={"lat": 12.0}, headers=h).json()["error"] == "invalid_location"
    assert client.put("/api/profile", json={"budget": "lots"}, headers=h).json()["error"] == "invalid_budget"
    assert client.get("/api/profile", headers=h).json()["diet"] == "jain"


# ---------------------------------------------------------------- isolation

def test_two_users_never_see_each_others_carts_or_orders(client):
    a, b = signup(client, diet="nonveg", city="Bengaluru"), signup(client, diet="nonveg", city="Bengaluru")
    pv_a = order_flow(client, a, "D0001")
    client.post("/api/cart/items", json={"dish_id": "D0002"}, headers=b)

    assert [i["dish_id"] for i in client.get("/api/cart", headers=a).json()["items"]] == ["D0001"]
    assert [i["dish_id"] for i in client.get("/api/cart", headers=b).json()["items"]] == ["D0002"]

    # B cannot use A's confirmation id, and A's order does not appear for B
    stolen = client.post("/api/orders", json={"confirmation_id": pv_a["confirmation_id"]}, headers=b)
    assert stolen.status_code == 422 and stolen.json()["error"] == "invalid_confirmation"

    placed = client.post("/api/orders", json={"confirmation_id": pv_a["confirmation_id"]}, headers=a)
    assert placed.status_code == 201
    oid = placed.json()["order_id"]
    assert client.get("/api/orders", headers=b).json() == {"orders": []}
    assert [o["order_id"] for o in client.get("/api/orders", headers=a).json()["orders"]] == [oid]

    # B asking about A's order gets the same answer as for an order that does not exist
    mine = client.get(f"/api/orders/{oid}", headers=b)
    ghost = client.get("/api/orders/TW00000000", headers=b)
    assert mine.status_code == ghost.status_code == 404
    assert mine.json()["error"] == ghost.json()["error"] == "order_not_found"
    assert client.post(f"/api/orders/{oid}/cancel", headers=b).status_code == 404
    assert client.get(f"/api/orders/{oid}", headers=a).json()["status"] in ("PLACED", "ACCEPTED")   # untouched

    # B clearing or editing their cart does not touch A
    client.delete("/api/cart", headers=b)
    assert client.delete("/api/cart/items/D0001", headers=b).status_code == 404
    client.post("/api/cart/items", json={"dish_id": "D0003"}, headers=a)
    assert client.get("/api/cart", headers=a).json()["item_count"] == 1


def test_full_order_over_http_then_cancel(client):
    h = signup(client, diet="nonveg", city="Bengaluru", budget=500)
    pv = order_flow(client, h, "D0001", 2)
    assert pv["total"] == 686 and pv["budget"]["over_budget"] is True
    r = client.post("/api/orders", json={"confirmation_id": pv["confirmation_id"]}, headers=h)   # nothing but the id
    assert r.status_code == 201 and r.json()["status"] == "PLACED" and r.json()["total"] == 686
    again = client.post("/api/orders", json={"confirmation_id": pv["confirmation_id"]}, headers=h)
    assert again.status_code == 409 and again.json()["error"] == "confirmation_used"
    done = client.post(f"/api/orders/{r.json()['order_id']}/cancel", headers=h)
    assert done.status_code == 200 and done.json()["status"] == "CANCELLED"
    assert client.post(f"/api/orders/{r.json()['order_id']}/cancel", headers=h).status_code == 409


def test_high_value_over_http_shows_the_rupee_sign_in_utf8(client):
    h = signup(client, diet="nonveg", city="Bengaluru")
    pv = order_flow(client, h, "D0001", 10)                                       # 3430
    r = client.post("/api/orders", json={"confirmation_id": pv["confirmation_id"]}, headers=h)
    assert r.status_code == 422 and r.json()["error"] == "high_value_ack_required"
    assert "application/json" in r.headers["content-type"]
    assert "₹3430" in r.content.decode("utf-8")                                   # real bytes, not an escape
    ok = client.post("/api/orders", json={"confirmation_id": pv["confirmation_id"], "high_value_ack": True}, headers=h)
    assert ok.status_code == 201


def test_search_and_menu_over_http(client):
    h = signup(client, diet="veg", allergens=["peanut"], city="Bangalore")
    s = client.get("/api/restaurants/search", params={"q": "dosa", "max_price": 300, "limit": 5}, headers=h)
    assert s.status_code == 200 and s.json()["city_used"] == "Bengaluru" and s.json()["count"] > 0
    assert client.get("/api/restaurants/R999/menu", headers=h).status_code == 404
    assert client.get("/api/restaurants/search", params={"limit": "many"}, headers=h).status_code == 422


# -------------------------------------------------------------- rate limits

@pytest.mark.parametrize("path,setting,make", [
    ("/api/auth/signup", "RATE_SIGNUP_PER_MIN", lambda i: {"email": f"rl{i}@example.com", "password": PASSWORD}),
    ("/api/auth/login", "RATE_LOGIN_PER_MIN", lambda i: {"email": "nobody@example.com", "password": "whatever-it-is"}),
    ("/api/eval/token", "RATE_EVAL_PER_MIN", lambda i: {"diet": "veg"}),
])
def test_rate_limit_on_signup_login_and_eval_token(client, monkeypatch, path, setting, make):
    monkeypatch.setattr(config, setting, 3)
    codes = [client.post(path, json=make(i)).status_code for i in range(5)]
    assert codes[3:] == [429, 429] and 429 not in codes[:3]
    r = client.post(path, json=make(9))
    assert r.json()["error"] == "rate_limited" and int(r.headers["retry-after"]) >= 1


def test_rate_limit_buckets_are_independent(client, monkeypatch):
    monkeypatch.setattr(config, "RATE_SIGNUP_PER_MIN", 1)
    assert client.post("/api/auth/signup", json={"email": "b1@example.com", "password": PASSWORD}).status_code == 201
    assert client.post("/api/auth/signup", json={"email": "b2@example.com", "password": PASSWORD}).status_code == 429
    assert client.post("/api/eval/token", json={}).status_code == 200            # a different bucket
    assert client.get("/health").status_code == 200


# --------------------------------------------------------------- JSON errors

def test_unknown_routes_and_bad_json_return_json_errors(client):
    r = client.get("/api/nothing-here")
    assert r.status_code == 404 and r.json()["error"] == "not_found"
    r = client.put("/api/cart")
    assert r.status_code == 405 and r.json()["error"] == "method_not_allowed"
    h = signup(client)
    r = client.post("/api/cart/items", content=b"{not json", headers={**h, "Content-Type": "application/json"})
    assert r.status_code == 422 and r.json()["error"] == "invalid_request"
    r = client.post("/api/cart/items", json={"quantity": 2}, headers=h)
    assert r.status_code == 422 and "dish_id" in r.json()["message"]
