"""Cart, preview, place, track, cancel: the rules that must hold no matter who calls core."""
from datetime import datetime, timedelta, timezone

import pytest

from app import config, core, geo
from app.errors import TwiggyError

T0 = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
CLOSED = ["R013", "R026", "R039", "R052", "R065", "R078", "R091", "R104", "R117"]


def first_dish(rid: str) -> str:
    return f"D{(int(rid[1:]) - 1) * 25 + 1:04d}"


_n = [0]


def mk(conn, **profile):
    """A new user with a profile. Defaults: nonveg, no allergens, city Bengaluru."""
    _n[0] += 1
    uid = core.create_user(conn, f"user{_n[0]}@example.com", "x", now=T0)
    profile.setdefault("diet", "nonveg")
    profile.setdefault("city", "Bengaluru")
    core.set_profile(conn, uid, **profile)
    return uid


def code(fn, *a, **kw):
    with pytest.raises(TwiggyError) as e:
        fn(*a, **kw)
    return e.value.code


# ------------------------------------------------------------------ cart

def test_r001_d0001_works_end_to_end(conn):
    u = mk(conn)
    assert core.get_menu(conn, core.get_profile(conn, u), "R001")["restaurant"]["id"] == "R001"
    cart = core.add_to_cart(conn, u, "D0001")
    assert cart["items"][0]["dish_id"] == "D0001" and cart["total"] == 343 and cart["restaurant"]["id"] == "R001"


def test_total_is_exactly_price_times_quantity_with_no_fees(conn):
    u = mk(conn)
    core.add_to_cart(conn, u, "D0001", 2)   # 343
    core.add_to_cart(conn, u, "D0002", 3)   # 286
    core.add_to_cart(conn, u, "D0001", 1)   # adds to the same line
    cart = core.view_cart(conn, u)
    assert [(i["dish_id"], i["quantity"]) for i in cart["items"]] == [("D0001", 3), ("D0002", 3)]
    assert cart["total"] == 343 * 3 + 286 * 3 == sum(i["line_total"] for i in cart["items"])
    pv = core.preview_order(conn, u, now=T0)
    assert pv["total"] == cart["total"]
    assert core.place_order(conn, u, pv["confirmation_id"], now=T0)["total"] == cart["total"]


def test_unsafe_dishes_cannot_be_added(conn):
    veg_peanut = mk(conn, diet="veg", allergens=["groundnut"])
    assert code(core.add_to_cart, conn, veg_peanut, "D0010") == "unsafe_dish"   # lemon rice, peanut
    assert code(core.add_to_cart, conn, veg_peanut, "D0002") == "unsafe_dish"   # chicken
    jain = mk(conn, diet="jain")
    assert code(core.add_to_cart, conn, jain, "D0001") == "unsafe_dish"         # dosa: veg but not jain_friendly
    assert core.add_to_cart(conn, jain, "D0005")["total"] == 286                # idli sambar is jain
    assert core.view_cart(conn, veg_peanut)["items"] == []


def test_unknown_allergen_fish_is_kept_blocked_and_noted(conn):
    u = mk(conn, city="Delhi", allergens=["fish", "peanut"])
    assert code(core.add_to_cart, conn, u, "D0352") == "unsafe_dish"           # D0352 = "Fish Fry"
    cart = core.view_cart(conn, u)
    assert "fish" in cart["profile_note"] and "no data" in cart["profile_note"]
    menu = core.get_menu(conn, core.get_profile(conn, u), "R015")
    assert all("fish" not in d["name"].lower() for d in menu["dishes"]) and "fish" in menu["profile_note"]
    s = core.search_restaurants(conn, core.get_profile(conn, u), query="fry")
    assert "profile_note" in s
    assert all("fish" not in d["name"].lower() for r in s["results"] for d in r["matching_dishes"])


def test_bad_inputs(conn):
    u = mk(conn)
    assert code(core.add_to_cart, conn, u, "D9999") == "dish_not_found"
    assert code(core.add_to_cart, conn, u, "D0001", 0) == "invalid_quantity"
    assert code(core.add_to_cart, conn, u, "D0001", "many") == "invalid_quantity"
    assert code(core.add_to_cart, conn, u, "D0001", 51) == "quantity_too_large"
    assert code(core.preview_order, conn, u) == "cart_empty"


@pytest.mark.parametrize("rid", CLOSED)
def test_every_closed_restaurant_refuses_orders(conn, rid):
    u = mk(conn, city=None)
    assert code(core.add_to_cart, conn, u, first_dish(rid)) == "restaurant_closed"


def test_closing_after_preview_blocks_place_and_keeps_the_id_alive(conn):
    u = mk(conn)
    core.add_to_cart(conn, u, "D0001")
    cid = core.preview_order(conn, u, now=T0)["confirmation_id"]
    conn.execute("UPDATE restaurants SET is_open = 0 WHERE id = 'R001'"); conn.commit()
    assert code(core.place_order, conn, u, cid, now=T0) == "restaurant_closed"
    conn.execute("UPDATE restaurants SET is_open = 1 WHERE id = 'R001'"); conn.commit()
    assert core.place_order(conn, u, cid, now=T0)["status"] == "PLACED"      # the failed check did not burn it


def test_one_restaurant_per_cart(conn):
    u = mk(conn)
    core.add_to_cart(conn, u, "D0001")
    assert code(core.add_to_cart, conn, u, "D0026") == "different_restaurant"
    core.clear_cart(conn, u)
    core.add_to_cart(conn, u, "D0026")
    cart = core.remove_from_cart(conn, u, "D0026")
    assert cart["items"] == [] and cart["restaurant"] is None


# ---------------------------------------------------- distance and city rules

def test_city_only_profile_may_order_from_another_city_with_warning_and_long_eta(conn):
    u = mk(conn, city="Bengaluru")
    cart = core.add_to_cart(conn, u, "D0026")                 # R002 is in Mumbai
    assert cart["restaurant"]["city"] == "Mumbai"
    assert any("Mumbai" in w and "Bengaluru" in w for w in cart["warnings"])
    assert cart["distance_km"] > 700
    assert cart["eta_minutes"] > 1000                          # about 845 km of travel
    pv = core.preview_order(conn, u, now=T0)                   # and it can be previewed and placed
    assert pv["warnings"] and pv["eta_minutes"] == cart["eta_minutes"]
    assert core.place_order(conn, u, pv["confirmation_id"], now=T0)["eta_minutes"] == cart["eta_minutes"]


def test_city_only_same_city_has_no_warning_and_eta_is_prep_plus_travel(conn):
    u = mk(conn, city="Bangalore")                             # alias
    cart = core.add_to_cart(conn, u, "D0001")                  # R001, Bengaluru, prep 10
    assert cart["warnings"] == []
    la, ln = conn.execute("SELECT AVG(lat), AVG(lng) FROM restaurants WHERE city='Bengaluru'").fetchone()
    r = conn.execute("SELECT lat, lng FROM restaurants WHERE id='R001'").fetchone()
    km = geo.haversine_km(la, ln, r["lat"], r["lng"])
    assert cart["eta_minutes"] == 10 + geo.travel_minutes(km)
    assert 0 < cart["distance_km"] < 30


def test_explicit_location_refuses_only_beyond_30_km(conn):
    r1 = conn.execute("SELECT lat, lng FROM restaurants WHERE id='R001'").fetchone()
    near = mk(conn, lat=r1["lat"] + 0.26, lng=r1["lng"])      # about 28.9 km north of R001
    far = mk(conn, lat=r1["lat"] + 0.28, lng=r1["lng"])       # about 31.1 km north of R001
    assert core.add_to_cart(conn, near, "D0001")["distance_km"] < 30
    assert code(core.add_to_cart, conn, far, "D0001") == "too_far"
    assert core.view_cart(conn, far)["items"] == []


def test_explicit_location_far_from_another_city_is_refused(conn):
    u = mk(conn, city="Bengaluru", lat=12.97, lng=77.59, address="MG Road")
    core.clear_cart(conn, u)
    assert code(core.add_to_cart, conn, u, "D0026") == "too_far"   # Mumbai restaurant


def test_too_far_restaurants_are_left_out_of_search_for_explicit_locations(conn):
    u = mk(conn, city="Bengaluru", lat=12.97, lng=77.59)
    p = core.get_profile(conn, u)
    assert core.search_restaurants(conn, p, limit=20)["too_far_hidden"] == 0       # own city: all within 30 km
    s = core.search_restaurants(conn, p, city="everywhere", limit=20)            # all cities
    assert s["too_far_hidden"] == 100 and s["count"] > 0                         # 120 restaurants - Bengaluru's 20
    assert all(r["distance_km"] <= 30 and r["city"] == "Bengaluru" for r in s["results"])
    c = mk(conn, city="Bengaluru")                                 # city-only: nothing is hidden
    assert core.search_restaurants(conn, core.get_profile(conn, c), city="Mumbai")["too_far_hidden"] == 0


def test_profile_without_any_location_still_gets_an_estimate_and_a_note(conn):
    u = mk(conn, city=None)
    cart = core.add_to_cart(conn, u, "D0001")
    assert cart["eta_minutes"] and any("no delivery location" in w for w in cart["warnings"])


def test_search_can_filter_by_eta(conn):
    p = core.get_profile(conn, mk(conn, city="Bengaluru"))
    s = core.search_restaurants(conn, p, query="", max_eta_minutes=30, limit=20)
    assert s["count"] > 0
    assert all(d["eta_minutes"] <= 30 for r in s["results"] for d in r["matching_dishes"])
    assert all(d["eta_minutes"] == d["prep_minutes"] + r["travel_minutes"]
               for r in s["results"] for d in r["matching_dishes"])


# ---------------------------------------------------- confirmation id design

def ready(conn, **profile):
    u = mk(conn, **profile)
    core.add_to_cart(conn, u, "D0001")
    return u


def test_confirmation_ids_are_random_and_unguessable(conn):
    u = ready(conn)
    ids = {core.preview_order(conn, u, now=T0)["confirmation_id"] for _ in range(5)}
    assert len(ids) == 5 and all(i.startswith("cf_") and len(i) >= 30 for i in ids)
    # the database never stores the id itself, only its hash
    stored = {r[0] for r in conn.execute("SELECT confirmation_hash FROM previews")}
    assert not (ids & stored)


def test_expires_after_ten_minutes(conn):
    u = ready(conn)
    pv = core.preview_order(conn, u, now=T0)
    assert pv["expires_in_minutes"] == 10
    assert code(core.place_order, conn, u, pv["confirmation_id"], now=T0 + timedelta(minutes=10)) == "confirmation_expired"
    ok = core.place_order(conn, u, pv["confirmation_id"], now=T0 + timedelta(minutes=9, seconds=59))
    assert ok["status"] == "PLACED"


def test_single_use(conn):
    u = ready(conn)
    cid = core.preview_order(conn, u, now=T0)["confirmation_id"]
    core.place_order(conn, u, cid, now=T0)
    assert code(core.place_order, conn, u, cid, now=T0) == "confirmation_used"
    assert len(core.list_orders(conn, u, now=T0)) == 1


def test_two_simultaneous_place_orders_make_exactly_one_order(tmp_path):
    import threading
    from app import catalog, db
    path = str(tmp_path / "race.db")
    setup = db.connect(path); db.init_db(setup); catalog.load_catalog(setup)
    u = ready(setup)
    cid = core.preview_order(setup, u, now=T0)["confirmation_id"]

    results, barrier = [], threading.Barrier(2)

    def attempt():
        c = db.connect(path)                      # each thread has its own connection, like two requests
        barrier.wait()
        try:
            results.append(core.place_order(c, u, cid, now=T0)["order_id"])
        except TwiggyError as e:
            results.append(e.code)
        finally:
            c.close()

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert sorted(r.startswith("TW") for r in results) == [False, True], results
    assert len(core.list_orders(setup, u, now=T0)) == 1
    setup.close()


def test_bound_to_the_user(conn):
    a, b = ready(conn), ready(conn)
    cid_a = core.preview_order(conn, a, now=T0)["confirmation_id"]
    assert code(core.place_order, conn, b, cid_a, now=T0) == "invalid_confirmation"    # stolen id is useless
    assert code(core.place_order, conn, b, "cf_made_up", now=T0) == "invalid_confirmation"  # same answer as unknown
    assert core.list_orders(conn, b, now=T0) == []
    assert core.place_order(conn, a, cid_a, now=T0)["status"] == "PLACED"               # owner still can


def test_bound_to_the_exact_cart(conn):
    u = ready(conn)
    cid = core.preview_order(conn, u, now=T0)["confirmation_id"]
    core.add_to_cart(conn, u, "D0002")                                  # cart changed after the preview
    assert code(core.place_order, conn, u, cid, now=T0) == "cart_changed"
    core.remove_from_cart(conn, u, "D0002")                             # changed back: same cart again
    assert core.place_order(conn, u, cid, now=T0)["status"] == "PLACED"

    u2 = ready(conn)
    cid2 = core.preview_order(conn, u2, now=T0)["confirmation_id"]
    core.add_to_cart(conn, u2, "D0001")                                 # quantity 1 -> 2
    assert code(core.place_order, conn, u2, cid2, now=T0) == "cart_changed"


def test_superseded_by_a_newer_preview(conn):
    u = ready(conn)
    first = core.preview_order(conn, u, now=T0)["confirmation_id"]
    second = core.preview_order(conn, u, now=T0 + timedelta(minutes=1))["confirmation_id"]
    assert code(core.place_order, conn, u, first, now=T0 + timedelta(minutes=1)) == "confirmation_superseded"
    assert core.place_order(conn, u, second, now=T0 + timedelta(minutes=1))["status"] == "PLACED"


def test_place_order_needs_only_the_confirmation_id(conn):
    u = ready(conn)
    cid = core.preview_order(conn, u, now=T0)["confirmation_id"]
    assert core.place_order(conn, u, cid, now=T0)["status"] == "PLACED"       # no flags at all


def test_user_confirmed_is_optional_and_only_false_blocks(conn):
    u = ready(conn)
    cid = core.preview_order(conn, u, now=T0)["confirmation_id"]
    assert code(core.place_order, conn, u, cid, user_confirmed=False, now=T0) == "not_confirmed"
    assert core.place_order(conn, u, cid, user_confirmed=True, now=T0)["status"] == "PLACED"   # id survived the "no"


def test_profile_is_rechecked_at_place_time(conn):
    u = mk(conn, diet="nonveg")
    core.add_to_cart(conn, u, "D0002")                                   # chicken
    cid = core.preview_order(conn, u, now=T0)["confirmation_id"]
    core.set_profile(conn, u, diet="veg", city="Bengaluru")              # user turned vegetarian meanwhile
    assert code(core.place_order, conn, u, cid, now=T0) == "unsafe_dish"
    assert core.view_cart(conn, u)["problems"][0]["code"] == "unsafe_dish"
    core.set_profile(conn, u, diet="nonveg", city="Bengaluru")
    assert core.place_order(conn, u, cid, now=T0)["status"] == "PLACED"


def test_preview_itself_refuses_an_unorderable_cart(conn):
    u = mk(conn, diet="nonveg")
    core.add_to_cart(conn, u, "D0002")
    core.set_profile(conn, u, diet="nonveg", allergens=["peanut", "dairy", "gluten", "soy", "egg", "shellfish", "nuts"],
                     city="Bengaluru")
    assert core.preview_order(conn, u, now=T0)["total"] == 286          # chicken has no allergens: still fine
    core.set_profile(conn, u, diet="veg", city="Bengaluru")
    assert code(core.preview_order, conn, u, now=T0) == "unsafe_dish"


# ------------------------------------------------------------- high value

def test_high_value_needs_a_second_yes_above_2000(conn):
    u = mk(conn, city="Bengaluru")
    core.add_to_cart(conn, u, "D0001", 10)                               # 3430
    pv = core.preview_order(conn, u, now=T0)
    assert pv["requires_high_value_ack"] is True and "ask again" in pv["next_step"]
    cid = pv["confirmation_id"]
    assert code(core.place_order, conn, u, cid, now=T0) == "high_value_ack_required"
    assert code(core.place_order, conn, u, cid, high_value_ack=False, now=T0) == "high_value_ack_required"
    assert code(core.place_order, conn, u, cid, high_value_ack="true", now=T0) == "high_value_ack_required"  # only real True
    order = core.place_order(conn, u, cid, high_value_ack=True, now=T0)   # the id was not burnt by the refusals
    assert order["total"] == 3430


def test_exactly_2000_needs_no_extra_ack_but_2100_does(conn):
    u = mk(conn, city="Pune")
    core.add_to_cart(conn, u, "D0559", 20)                               # Fruit Custard Rs 100 x 20
    pv = core.preview_order(conn, u, now=T0)
    assert pv["total"] == 2000 and pv["requires_high_value_ack"] is False
    assert core.place_order(conn, u, pv["confirmation_id"], now=T0)["total"] == 2000

    core.add_to_cart(conn, u, "D0559", 21)
    pv = core.preview_order(conn, u, now=T0)
    assert pv["total"] == 2100 and pv["requires_high_value_ack"] is True
    assert code(core.place_order, conn, u, pv["confirmation_id"], now=T0) == "high_value_ack_required"


def test_budget_is_reported_but_never_blocks(conn):
    u = mk(conn, budget=300)
    cart = core.add_to_cart(conn, u, "D0001")
    assert cart["budget"] == {"amount": 300, "remaining": -43, "over_budget": True}
    assert any("over your budget" in w for w in cart["warnings"])
    assert core.preview_order(conn, u, now=T0)["budget"]["over_budget"] is True


# ---------------------------------------------------------------- lifecycle

def place(conn, u, at=T0, dish="D0001"):
    core.add_to_cart(conn, u, dish)
    cid = core.preview_order(conn, u, now=at)["confirmation_id"]
    return core.place_order(conn, u, cid, now=at)


def test_status_is_computed_from_time_since_placing(conn):
    u = mk(conn)
    o = place(conn, u)
    prep, eta = 10, o["eta_minutes"]
    at = lambda m: core.track_order(conn, u, o["order_id"], now=T0 + timedelta(minutes=m))
    assert at(0)["status"] == "PLACED"
    assert at(0.9)["status"] == "PLACED"
    assert at(1)["status"] == "ACCEPTED"
    assert at(2.9)["status"] == "ACCEPTED"
    assert at(3)["status"] == "PREPARING"
    assert at(prep - 0.1)["status"] == "PREPARING"
    assert at(prep)["status"] == "OUT_FOR_DELIVERY"
    assert at(eta - 0.1)["status"] == "OUT_FOR_DELIVERY"
    assert at(eta)["status"] == "DELIVERED"
    assert at(eta + 500)["status"] == "DELIVERED"
    assert at(eta)["minutes_remaining"] == 0 and at(0)["minutes_remaining"] == eta
    assert [s["status"] for s in at(3)["timeline"] if s["reached"]] == ["PLACED", "ACCEPTED", "PREPARING"]


def test_cancel_only_before_preparing(conn):
    u = mk(conn)
    o = place(conn, u)
    oid = o["order_id"]
    assert code(core.cancel_order, conn, u, oid, now=T0 + timedelta(minutes=3)) == "cannot_cancel"
    assert core.track_order(conn, u, oid, now=T0 + timedelta(minutes=3))["status"] == "PREPARING"
    done = core.cancel_order(conn, u, oid, now=T0 + timedelta(minutes=2))      # ACCEPTED: allowed
    assert done["status"] == "CANCELLED" and done["can_cancel"] is False
    assert code(core.cancel_order, conn, u, oid, now=T0 + timedelta(minutes=2)) == "already_cancelled"
    assert core.track_order(conn, u, oid, now=T0 + timedelta(minutes=500))["status"] == "CANCELLED"


def test_delivered_orders_cannot_be_cancelled(conn):
    u = mk(conn)
    o = place(conn, u)
    late = T0 + timedelta(minutes=o["eta_minutes"] + 1)
    assert code(core.cancel_order, conn, u, o["order_id"], now=late) == "cannot_cancel"


def test_order_keeps_a_snapshot_of_names_and_prices(conn):
    u = mk(conn)
    o = place(conn, u)
    conn.execute("UPDATE dishes SET price = 999, name = 'Changed' WHERE id = 'D0001'"); conn.commit()
    again = core.track_order(conn, u, o["order_id"], now=T0)
    assert again["items"][0]["name"] == "Mysore Masala Dosa" and again["total"] == 343


def test_placing_empties_the_cart(conn):
    u = mk(conn)
    place(conn, u)
    assert core.view_cart(conn, u)["items"] == []


# ---------------------------------------------------------------- isolation

def test_carts_and_orders_are_private_per_user(conn):
    a, b = mk(conn), mk(conn)
    core.add_to_cart(conn, a, "D0001")
    assert core.view_cart(conn, b)["items"] == []
    o = place(conn, b, dish="D0002")
    assert code(core.track_order, conn, a, o["order_id"], now=T0) == "order_not_found"
    assert code(core.cancel_order, conn, a, o["order_id"], now=T0) == "order_not_found"
    assert code(core.track_order, conn, a, "TWNOPE000", now=T0) == "order_not_found"   # same answer as "not yours"
    assert core.list_orders(conn, a, now=T0) == [] and len(core.list_orders(conn, b, now=T0)) == 1
    assert core.view_cart(conn, a)["items"][0]["dish_id"] == "D0001"
    assert core.track_order(conn, b, o["order_id"], now=T0)["status"] == "PLACED"      # b's order untouched by a's attempt


def test_duplicate_email_is_rejected(conn):
    core.create_user(conn, "Dup@Example.com", "x")
    assert code(core.create_user, conn, "dup@example.com", "x") == "email_taken"
    assert code(core.create_user, conn, "not-an-email", "x") == "invalid_email"
