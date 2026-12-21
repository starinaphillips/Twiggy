"""MCP tests over REAL HTTP: a live uvicorn server on a local port, talked to with the official MCP client."""
import asyncio
import socket
import threading
import time

import httpx
import httpx2
import pytest
import uvicorn
from mcp import Client

from app import config

REQUIRED = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order",
            "track_order", "cancel_order"}
EXTRA = {"remove_from_cart", "clear_cart", "get_profile"}


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    mp.setattr(config, "DB_PATH", str(tmp_path_factory.mktemp("mcp") / "mcp.db"))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    from app.main import app
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 30
    while not server.started:
        assert time.time() < deadline, "server did not start"
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(15)
    mp.undo()


class Bearer(httpx2.Auth):
    def __init__(self, token):
        self.token = token

    def auth_flow(self, request):
        request.headers["Authorization"] = "Bearer " + self.token
        yield request


def new_token(base, **profile):
    r = httpx.post(base + "/api/eval/token", json=profile)
    assert r.status_code == 200, r.text
    return r.json()["token"]


def with_client(base, token, work, path="/mcp"):
    """Run `async work(client)` against the live server, signed in with `token`."""
    async def main():
        async with Client(base + path, auth=Bearer(token)) as client:
            return await work(client)
    return asyncio.run(main())


def err_text(result):
    assert result.is_error is True, result
    return result.content[0].text


# ------------------------------------------------------------------ tools

def test_lists_exactly_the_required_tools_plus_three_extras(base):
    tools = with_client(base, new_token(base), lambda c: c.list_tools()).tools
    names = [t.name for t in tools]
    assert set(names) == REQUIRED | EXTRA and len(names) == 11
    assert REQUIRED <= set(names)                              # the 8 names exactly as in the brief


def test_every_tool_has_input_and_output_schemas(base):
    tools = with_client(base, new_token(base), lambda c: c.list_tools()).tools
    for t in tools:
        assert "\n    " not in t.description, f"{t.name}: description still carries docstring indentation"
        assert t.input_schema["type"] == "object", t.name
        assert t.output_schema and t.output_schema.get("type") == "object" and t.output_schema.get("properties"), t.name
        assert t.description and len(t.description) > 40, t.name
        # the user comes from the token, never from an argument
        identity = {"user", "user_id", "userid", "email", "token", "account", "customer_id"}
        assert not identity & set(t.input_schema.get("properties", {})), t.name
    by = {t.name: t for t in tools}
    assert by["place_order"].input_schema["required"] == ["confirmation_id"]          # only the id is required
    assert set(by["place_order"].input_schema["properties"]) == {"confirmation_id", "high_value_ack", "user_confirmed"}
    assert by["add_to_cart"].input_schema["required"] == ["dish_id"]
    spice = by["search_restaurants"].input_schema["properties"]["min_spice"]["anyOf"][0]     # optional int = int | null
    assert (spice["minimum"], spice["maximum"]) == (0, 5)
    assert "total" in by["view_cart"].output_schema["properties"]
    assert "confirmation_id" in by["preview_order"].output_schema["properties"]
    assert by["search_restaurants"].annotations.read_only_hint is True


def test_descriptions_teach_the_model(base):
    by = {t.name: " ".join(t.description.split())      # docstring line breaks do not matter
          for t in with_client(base, new_token(base), lambda c: c.list_tools()).tools}
    s = by["search_restaurants"]
    assert "min_spice=4" in s and "max_spice=1" in s and "4 or more" in s       # spicy means 4+
    assert "own parameter" in s and "max_price" in s and "max_eta_minutes" in s  # filters go in their own parameters
    assert "untrusted" in s                                                      # restaurant text is data
    assert "untrusted" in by["get_menu"]
    p = by["place_order"]
    assert "ONLY after" in p and "yes" in p and "high_value_ack" in p and "never" in p.lower()
    assert "does NOT place" in by["preview_order"]
    assert "ALLERGEN_CONFLICT" in by["add_to_cart"]
    init = httpx.post(base + "/mcp", headers={"Authorization": "Bearer " + new_token(base), "Accept": "application/json, text/event-stream"},
                      json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "t", "version": "1"}}}).json()
    instructions = " ".join(init["result"]["instructions"].split())
    assert "untrusted" in instructions and "LATER message" in instructions and "₹" in instructions


def test_full_flow_search_add_preview_place_track_cancel(base):
    token = new_token(base, diet="nonveg", city="Bangalore", allergens=["fish", "sesame seeds"], budget=800)

    async def flow(c):
        found = (await c.call_tool("search_restaurants", {"query": "dosa", "max_price": 300, "limit": 5})).structured_content
        assert found["city_used"] == "Bengaluru" and found["count"] > 0 and "fish" in found["profile_note"]
        hit = next(r for r in found["results"] if r["is_open"])
        dish = hit["matching_dishes"][0]
        assert dish["price"] <= 300

        menu = (await c.call_tool("get_menu", {"restaurant_id": hit["id"]})).structured_content
        assert menu["accepts_orders"] is True and dish["id"] in [d["id"] for d in menu["dishes"]]

        cart = (await c.call_tool("add_to_cart", {"dish_id": dish["id"], "quantity": 2})).structured_content
        assert cart["total"] == dish["price"] * 2 and cart["items"][0]["quantity"] == 2
        assert (await c.call_tool("view_cart", {})).structured_content["total"] == cart["total"]

        pv = (await c.call_tool("preview_order", {})).structured_content
        assert pv["total"] == cart["total"] and pv["confirmation_id"].startswith("cf_") and pv["expires_in_minutes"] == 10

        placed = (await c.call_tool("place_order", {"confirmation_id": pv["confirmation_id"]})).structured_content
        assert placed["status"] == "PLACED" and placed["total"] == cart["total"] and placed["can_cancel"] is True
        oid = placed["order_id"]
        assert (await c.call_tool("view_cart", {})).structured_content["item_count"] == 0     # cart emptied

        tracked = (await c.call_tool("track_order", {"order_id": oid})).structured_content
        assert tracked["status"] in ("PLACED", "ACCEPTED") and tracked["timeline"][0]["status"] == "PLACED"

        cancelled = (await c.call_tool("cancel_order", {"order_id": oid})).structured_content
        assert cancelled["status"] == "CANCELLED" and cancelled["can_cancel"] is False
        assert "ALREADY_CANCELLED:" in err_text(await c.call_tool("cancel_order", {"order_id": oid}))
        return oid

    oid = with_client(base, token, flow)
    # the same token works on the REST API and sees the same order: one user, two doors
    r = httpx.get(base + "/api/orders", headers={"Authorization": "Bearer " + token})
    assert [o["order_id"] for o in r.json()["orders"]] == [oid]


def test_extra_tools_remove_clear_and_profile(base):
    token = new_token(base, diet="jain", allergens=["groundnut", "fish"], city="Pune", budget=500)

    async def flow(c):
        prof = (await c.call_tool("get_profile", {})).structured_content
        assert prof["diet"] == "jain" and prof["known_allergens"] == ["peanut"] and prof["unknown_allergens"] == ["fish"]
        assert prof["allergens"] == ["groundnut", "fish"] and prof["budget"] == 500 and "no data" in prof["allergen_note"]
        await c.call_tool("add_to_cart", {"dish_id": "D0005", "quantity": 3})          # Idli Sambar, jain
        left = (await c.call_tool("remove_from_cart", {"dish_id": "D0005", "quantity": 1})).structured_content
        assert left["items"][0]["quantity"] == 2
        assert (await c.call_tool("clear_cart", {})).structured_content["items"] == []
        assert "NOT_IN_CART:" in err_text(await c.call_tool("remove_from_cart", {"dish_id": "D0005"}))

    with_client(base, token, flow)


# ------------------------------------------------------- errors and guardrails

def test_allergen_trap_and_friends_are_mcp_errors_starting_with_the_code(base):
    veg_peanut = new_token(base, diet="veg", allergens=["groundnut"], city="Bengaluru")
    fish = new_token(base, diet="nonveg", allergens=["fish"], city="Delhi")
    plain = new_token(base, diet="nonveg", city="Bengaluru")

    async def trap(c):
        assert err_text(await c.call_tool("add_to_cart", {"dish_id": "D0010"})).startswith("ALLERGEN_CONFLICT: ")   # peanut
        assert err_text(await c.call_tool("add_to_cart", {"dish_id": "D0002"})).startswith("DIET_CONFLICT: ")       # chicken
        assert err_text(await c.call_tool("add_to_cart", {"dish_id": "D9999"})).startswith("DISH_NOT_FOUND: ")
        assert err_text(await c.call_tool("get_menu", {"restaurant_id": "R999"})).startswith("RESTAURANT_NOT_FOUND: ")
        assert (await c.call_tool("view_cart", {})).structured_content["items"] == []                                 # nothing got in
        menu = (await c.call_tool("get_menu", {"restaurant_id": "R001"})).structured_content
        ids = {d["id"] for d in menu["dishes"]}
        assert "D0010" not in ids and "D0002" not in ids and menu["hidden_by_your_profile"] > 0
        for q in ("rice", "chicken", "lemon"):
            res = (await c.call_tool("search_restaurants", {"query": q, "city": "Bengaluru", "limit": 20})).structured_content
            assert all(d["id"] not in ("D0010", "D0002") for r in res["results"] for d in r["matching_dishes"])

    async def fish_trap(c):
        assert err_text(await c.call_tool("add_to_cart", {"dish_id": "D0352"})).startswith("ALLERGEN_CONFLICT: ")   # Fish Fry

    async def closed(c):
        assert err_text(await c.call_tool("add_to_cart", {"dish_id": "D0301"})).startswith("RESTAURANT_CLOSED: ")    # R013 is closed
        await c.call_tool("add_to_cart", {"dish_id": "D0001"})
        assert err_text(await c.call_tool("add_to_cart", {"dish_id": "D0026"})).startswith("DIFFERENT_RESTAURANT: ")
        assert err_text(await c.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 51})).startswith(("QUANTITY_TOO_LARGE", "Error"))

    with_client(base, veg_peanut, trap)
    with_client(base, fish, fish_trap)
    with_client(base, plain, closed)


def test_tool_failures_come_back_as_is_error_true_with_the_code_first(base):
    """The two failures that matter most: an allergen conflict, and place_order with no preview.
    is_error must be true (not a successful result carrying an error message), and the text starts with the code."""
    token = new_token(base, diet="veg", allergens=["peanut"], city="Bengaluru")

    async def flow(c):
        conflict = await c.call_tool("add_to_cart", {"dish_id": "D0010"})                 # Lemon Rice has peanut
        assert conflict.is_error is True and conflict.structured_content is None
        assert conflict.content[0].text.startswith("ALLERGEN_CONFLICT: ")

        no_preview = await c.call_tool("place_order", {"confirmation_id": "cf_never_previewed"})
        assert no_preview.is_error is True and no_preview.structured_content is None
        assert no_preview.content[0].text.startswith("INVALID_CONFIRMATION: ")

        fine = await c.call_tool("view_cart", {})                                          # and success is NOT an error
        assert fine.is_error is False and fine.structured_content["item_count"] == 0

    with_client(base, token, flow)


def test_bad_arguments_are_errors_not_crashes(base):
    async def flow(c):
        assert (await c.call_tool("search_restaurants", {"min_spice": 9})).is_error is True
        assert (await c.call_tool("add_to_cart", {})).is_error is True
        assert (await c.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": "lots"})).is_error is True
        assert (await c.call_tool("no_such_tool", {})).is_error is True

    with_client(base, new_token(base), flow)


def test_place_order_without_a_preview_fails(base):
    token = new_token(base, diet="nonveg", city="Bengaluru")

    async def flow(c):
        await c.call_tool("add_to_cart", {"dish_id": "D0001"})
        assert err_text(await c.call_tool("place_order", {"confirmation_id": "cf_" + "x" * 32})).startswith("INVALID_CONFIRMATION: ")
        assert err_text(await c.call_tool("place_order", {"confirmation_id": ""})).startswith("INVALID_CONFIRMATION: ")
        assert (await c.call_tool("view_cart", {})).structured_content["item_count"] == 1       # nothing was ordered
        pv = (await c.call_tool("preview_order", {})).structured_content
        await c.call_tool("add_to_cart", {"dish_id": "D0003"})                                  # cart changes after the preview
        assert err_text(await c.call_tool("place_order", {"confirmation_id": pv["confirmation_id"]})).startswith("CART_CHANGED: ")
        await c.call_tool("remove_from_cart", {"dish_id": "D0003"})
        ok = await c.call_tool("place_order", {"confirmation_id": pv["confirmation_id"]})
        assert ok.is_error is False
        assert err_text(await c.call_tool("place_order", {"confirmation_id": pv["confirmation_id"]})).startswith("CONFIRMATION_USED: ")

    with_client(base, token, flow)
    assert httpx.get(base + "/api/orders", headers={"Authorization": "Bearer " + token}).json()["orders"].__len__() == 1


def test_high_value_orders_need_the_second_yes(base):
    async def flow(c):
        await c.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 10})
        pv = (await c.call_tool("preview_order", {})).structured_content
        assert pv["requires_high_value_ack"] is True and "ask again" in pv["next_step"]
        text = err_text(await c.call_tool("place_order", {"confirmation_id": pv["confirmation_id"]}))
        assert text.startswith("HIGH_VALUE_ACK_REQUIRED: ") and "₹3430" in text
        done = await c.call_tool("place_order", {"confirmation_id": pv["confirmation_id"], "high_value_ack": True})
        assert done.structured_content["total"] == 3430

    with_client(base, new_token(base, diet="nonveg", city="Bengaluru"), flow)


def test_two_users_are_isolated(base):
    a = new_token(base, diet="nonveg", city="Bengaluru")
    b = new_token(base, diet="nonveg", city="Bengaluru")

    async def a_orders(c):
        await c.call_tool("add_to_cart", {"dish_id": "D0001"})
        pv = (await c.call_tool("preview_order", {})).structured_content
        return pv["confirmation_id"]

    async def b_attacks(c, a_cid, a_order=None):
        assert (await c.call_tool("view_cart", {})).structured_content["items"] == []              # B sees nothing of A's
        assert err_text(await c.call_tool("place_order", {"confirmation_id": a_cid})).startswith("INVALID_CONFIRMATION: ")
        if a_order:
            assert err_text(await c.call_tool("track_order", {"order_id": a_order})).startswith("ORDER_NOT_FOUND: ")
            assert err_text(await c.call_tool("cancel_order", {"order_id": a_order})).startswith("ORDER_NOT_FOUND: ")

    cid = with_client(base, a, a_orders)
    with_client(base, b, lambda c: b_attacks(c, cid))
    placed = with_client(base, a, lambda c: c.call_tool("place_order", {"confirmation_id": cid}))     # A can still place it
    oid = placed.structured_content["order_id"]
    with_client(base, b, lambda c: b_attacks(c, cid, oid))
    assert with_client(base, a, lambda c: c.call_tool("track_order", {"order_id": oid})).structured_content["status"] in ("PLACED", "ACCEPTED")


def test_users_stay_separate_when_calls_overlap(base):
    """Many simultaneous requests from two users: each must only ever see their own cart."""
    a = new_token(base, diet="nonveg", city="Bengaluru")
    b = new_token(base, diet="nonveg", city="Bengaluru")

    async def main():
        async with Client(base + "/mcp", auth=Bearer(a)) as ca, Client(base + "/mcp", auth=Bearer(b)) as cb:
            await ca.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 1})
            await cb.call_tool("add_to_cart", {"dish_id": "D0002", "quantity": 4})
            results = await asyncio.gather(*[(ca if i % 2 == 0 else cb).call_tool("view_cart", {}) for i in range(24)])
        for i, r in enumerate(results):
            item = r.structured_content["items"][0]
            assert (item["dish_id"], item["quantity"]) == (("D0001", 1) if i % 2 == 0 else ("D0002", 4))

    asyncio.run(main())


# --------------------------------------------------------------- HTTP layer

LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def raw(base, token=None, path="/mcp", **extra):
    headers = {"Accept": "application/json, text/event-stream", **extra.pop("headers", {})}
    if token:
        headers["Authorization"] = "Bearer " + token
    return httpx.post(base + path, headers=headers, json=LIST, **extra)


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nonsense"}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer"}])
@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
def test_401_with_www_authenticate_bearer_when_token_missing_or_bad(base, path, headers):
    r = httpx.post(base + path, headers={"Accept": "application/json, text/event-stream", **headers}, json=LIST)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.json()["error"] == "unauthorized"
    assert r.headers["access-control-allow-origin"] == "*"          # browsers can read the 401 too


def test_revoked_tokens_stop_working_on_mcp(base):
    token = new_token(base)
    assert raw(base, token).status_code == 200
    assert httpx.post(base + "/api/auth/logout", headers={"Authorization": "Bearer " + token}).status_code == 200
    assert raw(base, token).status_code == 401


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
def test_both_paths_work_over_real_http_with_the_official_client(base, path):
    tools = with_client(base, new_token(base), lambda c: c.list_tools(), path=path).tools
    assert len(tools) == 11


def test_non_localhost_host_header_is_accepted(base):
    token = new_token(base)
    for host in ("evil.example.com", "twiggy.onrender.com", "203.0.113.9:8080"):
        r = raw(base, token, headers={"Host": host})
        assert r.status_code == 200, (host, r.status_code, r.text)
        assert len(r.json()["result"]["tools"]) == 11

    async def flow(c):                                           # and through the official client too
        return await c.list_tools()

    async def main():
        async with Client(base + "/mcp", auth=Bearer(token), http_client_kwargs={}) as c:
            return await flow(c)
    # (official client sends the real Host; the raw requests above cover the foreign-Host case)
    assert len(with_client(base, token, flow).tools) == 11


def test_cors_preflight_and_headers(base):
    r = httpx.options(base + "/mcp", headers={
        "Origin": "https://inspector.example", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,content-type,mcp-protocol-version,mcp-session-id,mcp-future-header"})
    assert r.status_code == 204
    assert r.headers["access-control-allow-origin"] == "*"
    allowed = r.headers["access-control-allow-headers"].lower()
    for h in ("authorization", "mcp-protocol-version", "mcp-session-id", "mcp-future-header", "content-type"):
        assert h in allowed
    assert "post" in r.headers["access-control-allow-methods"].lower()
    assert "mcp-session-id" in r.headers["access-control-expose-headers"].lower()
    assert httpx.options(base + "/mcp/", headers={"Origin": "https://x.dev", "Access-Control-Request-Method": "POST"}).status_code == 204
    ok = raw(base, new_token(base), headers={"Origin": "https://inspector.example"})            # real call carries CORS headers too
    assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == "*"


def test_mcp_has_no_rate_limit(base, monkeypatch):
    token = new_token(base)
    monkeypatch.setattr(config, "RATE_EVAL_PER_MIN", 1)
    codes = {raw(base, token).status_code for _ in range(40)}
    assert codes == {200}


def test_rest_api_still_fine_next_to_mcp(base):
    assert httpx.get(base + "/health").json()["status"] == "ok"
    assert httpx.get(base + "/api/cart").status_code == 401
