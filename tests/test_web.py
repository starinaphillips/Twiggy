"""The web app's server side: static files, the live order stream, and the catalog event the cards are drawn from."""
import json

from tests.fake_llm import FakeLLM, call, say
from tests.test_agent import Chat, conn, new_user, world  # noqa: F401  (fixtures for the catalog-event test)
from tests.test_api import PASSWORD, client, fresh_limits, order_flow, signup  # noqa: F401


def events(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        name, data = None, None
        for line in block.split("\n"):
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data = json.loads(line[5:].strip())
        if name:
            out.append((name, data))
    return out


def place(client, h):
    pv = order_flow(client, h)
    r = client.post("/api/orders", json={"confirmation_id": pv["confirmation_id"]}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()["order_id"]


def test_index_and_assets_are_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"] and "Twiggy Genie" in r.text
    assert 'id="demo-login"' in r.text and 'id="composer"' in r.text
    assert client.get("/static/app.js").status_code == 200
    assert "text/css" in client.get("/static/app.css").headers["content-type"]
    assert client.get("/api/does-not-exist").json()["error"] == "not_found"
    assert client.get("/healthz").status_code == 200


def test_order_stream_needs_a_token_and_hides_other_users_orders(client):
    a, b = signup(client), signup(client)
    oid = place(client, a)
    assert client.get(f"/api/orders/{oid}/stream").status_code == 401
    r = client.get(f"/api/orders/{oid}/stream", headers=b)
    assert r.status_code == 404 and r.json()["error"] == "order_not_found"


def test_order_stream_sends_status_then_ends_when_cancelled(client):
    h = signup(client)
    oid = place(client, h)
    assert client.post(f"/api/orders/{oid}/cancel", headers=h).status_code == 200
    r = client.get(f"/api/orders/{oid}/stream", headers=h)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    evs = events(r.text)
    assert [n for n, _ in evs] == ["status", "end"]
    assert evs[0][1]["order_id"] == oid and evs[0][1]["status"] == "CANCELLED"


def test_order_stream_follows_an_order_to_delivery(client, monkeypatch):
    from app import api, config
    monkeypatch.setattr(config, "SIM_SPEED", 6000)            # one real second is 100 order minutes
    monkeypatch.setattr(api, "TRACK_POLL_SECONDS", 0.05)
    h = signup(client)
    oid = place(client, h)
    evs = events(client.get(f"/api/orders/{oid}/stream", headers=h).text)
    statuses = [d["status"] for n, d in evs if n == "status"]
    assert statuses[-1] == "DELIVERED" and evs[-1][0] == "end"
    from app import core
    ranks = [core.STATUSES.index(x) for x in statuses]
    assert ranks == sorted(ranks)                              # the status only ever moves forward
    assert len(set(statuses)) >= 3                             # and we saw it move, not just the end
    assert all(d["items"] and d["total"] for n, d in evs if n == "status")


def test_chat_stream_carries_catalog_data_for_the_cards(conn):
    """Search and menu results travel as a `catalog` event, so the page draws prices from data, not from the reply."""
    uid = new_user(conn, diet="veg", allergens=["peanut"])
    ev = Chat(uid).say("noodles", FakeLLM(call("search_restaurants", query="veg noodles", max_price=300),
                                          call("get_menu", restaurant_id="R019"), say("Here you go.")))
    cat = [e["data"] for e in ev if e["event"] == "catalog"]
    assert [c["tool"] for c in cat] == ["search_restaurants", "get_menu"]
    first_dish = cat[0]["result"]["results"][0]["matching_dishes"][0]
    assert isinstance(first_dish["price"], int) and first_dish["name"]
    assert cat[1]["result"]["restaurant"]["id"] == "R019" and cat[1]["result"]["dishes"]
