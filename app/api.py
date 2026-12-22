"""REST API. A thin layer: it checks who you are, then calls core.py. No business rules live here.

Every route except signup, login and the eval token needs `Authorization: Bearer <token>`,
and every cart/order route is scoped to the user behind that token.
"""
import json
import re
import secrets
from typing import Any

import anyio
from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import auth, config, core, db, ratelimit, safety
from .errors import TwiggyError

router = APIRouter(prefix="/api")


# ------------------------------------------------------------- dependencies

def get_conn():
    """One database connection per request, always closed."""
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


def current_user(request: Request, conn=Depends(get_conn)) -> int:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise TwiggyError("unauthorized", "Send your token as 'Authorization: Bearer <token>'.")
    user_id = auth.user_for_token(conn, token)
    if user_id is None:
        raise TwiggyError("unauthorized", "That token is invalid, expired or was signed out.")
    request.state.token = token
    return user_id


def limited(bucket: str, setting: str):
    def check(request: Request):
        client = request.client.host if request.client else "unknown"
        ratelimit.check(bucket, client, getattr(config, setting))   # setting read now, not at import
    return check


# ------------------------------------------------------------ input helpers

def as_text_list(value: Any) -> list[str]:
    """Any allergen input -> list of strings. Never rejects: a string is split on commas,
    odd items are stringified, and sizes are capped so nobody can send a megabyte."""
    if value is None:
        parts = []
    elif isinstance(value, str):
        parts = re.split(r"[,;\n]", value)
    elif isinstance(value, (list, tuple, set)):
        parts = list(value)
    else:
        parts = [value]
    out = []
    for p in parts[:50]:
        if p is None:
            continue
        s = str(p).strip()[:100]
        if s:
            out.append(s)
    return out


def as_text(value: Any, limit: int = 200) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    s = str(value).strip()[:limit]
    return s or None


class ProfileFields(BaseModel):
    diet: Any = None
    allergens: Any = None
    city: Any = None
    budget: Any = None
    address: Any = None
    lat: Any = None
    lng: Any = None


class SignupIn(ProfileFields):
    email: str
    password: str


class LoginIn(BaseModel):
    email: str
    password: str


class AddItemIn(BaseModel):
    dish_id: str
    quantity: int = 1


class PlaceIn(BaseModel):
    confirmation_id: str
    high_value_ack: bool = False
    user_confirmed: bool = True       # optional; only an explicit false blocks the order


def _save_profile(conn, user_id: int, fields: ProfileFields, partial: bool) -> None:
    """Store a profile. With partial=True, fields that were not sent keep their stored value."""
    sent = fields.model_fields_set
    merged = core.get_raw_profile(conn, user_id) if partial else {}
    for name in ("diet", "allergens", "city", "budget", "address", "lat", "lng"):
        if not partial or name in sent:
            merged[name] = getattr(fields, name)
    core.set_profile(conn, user_id, diet=as_text(merged.get("diet")), allergens=as_text_list(merged.get("allergens")),
                     city=as_text(merged.get("city"), 100), budget=merged.get("budget"),
                     address=as_text(merged.get("address"), 300), lat=merged.get("lat"), lng=merged.get("lng"))


# ------------------------------------------------------------------- auth

@router.post("/auth/signup", status_code=201, dependencies=[Depends(limited("signup", "RATE_SIGNUP_PER_MIN"))])
def signup(body: SignupIn, conn=Depends(get_conn)):
    auth.check_password_rules(body.password)
    user_id = core.create_user(conn, body.email, auth.hash_password(body.password))
    try:
        _save_profile(conn, user_id, body, partial=False)
    except TwiggyError:
        with conn:                                    # a bad profile must not leave a half-made account
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        raise
    return {"token": auth.issue_token(conn, user_id), "user": core.profile_view(conn, user_id)}


@router.post("/auth/login", dependencies=[Depends(limited("login", "RATE_LOGIN_PER_MIN"))])
def login(body: LoginIn, conn=Depends(get_conn)):
    row = conn.execute("SELECT id, password_hash FROM users WHERE email = ?", (body.email.strip().lower(),)).fetchone()
    if row is None:
        auth.spend_time_like_a_login()
        ok = False
    else:
        ok = auth.verify_password(body.password, row["password_hash"])
    if not ok:     # one message for "no such email" and "wrong password"
        raise TwiggyError("invalid_credentials", "Wrong email or password.")
    return {"token": auth.issue_token(conn, row["id"]), "user": core.profile_view(conn, row["id"])}


@router.post("/auth/logout")
def logout(request: Request, user_id: int = Depends(current_user), conn=Depends(get_conn)):
    auth.revoke_token(conn, request.state.token)
    return {"ok": True}


@router.post("/eval/token", dependencies=[Depends(limited("eval", "RATE_EVAL_PER_MIN"))])
def eval_token(body: Any = Body(default=None), conn=Depends(get_conn)):
    """Make a brand-new user with the given profile and return its token.

    Deliberately forgiving: any allergen strings (fish, "sesame seeds", numbers...) and any city
    text are accepted and stored as typed. An unknown diet becomes 'veg' (the strictest common
    one) and an unusable budget is ignored, because a test harness should get a working token.
    """
    body = body if isinstance(body, dict) else {}
    try:
        diet = safety.normalize_diet(as_text(body.get("diet")))
    except TwiggyError:
        diet = "veg"
    budget = body.get("budget")
    try:
        budget = int(float(budget)) if not isinstance(budget, bool) and budget not in (None, "") else None
        budget = budget if budget and budget > 0 else None
    except (TypeError, ValueError, OverflowError):
        budget = None
    user_id = core.create_user(conn, f"eval-{secrets.token_hex(8)}@eval.twiggy.local", auth.unusable_password_hash())
    core.set_profile(conn, user_id, diet=diet, allergens=as_text_list(body.get("allergens")),
                     city=as_text(body.get("city"), 100), budget=budget)
    return {"token": auth.issue_token(conn, user_id, kind="eval")}


# ---------------------------------------------------------------- profile

@router.get("/profile")
def get_profile(user_id: int = Depends(current_user), conn=Depends(get_conn)):
    return core.profile_view(conn, user_id)


@router.put("/profile")
def update_profile(body: ProfileFields, user_id: int = Depends(current_user), conn=Depends(get_conn)):
    """Only the fields you send change; the rest keep their value. Send null to clear one."""
    _save_profile(conn, user_id, body, partial=True)
    return core.profile_view(conn, user_id)


# ----------------------------------------------------------------- browse

@router.get("/restaurants/search")
def search(q: str = "", city: str | None = None, cuisine: str | None = None, max_price: int | None = None,
           min_spice: int | None = None, max_spice: int | None = None, max_eta_minutes: int | None = None,
           only_open: bool = False, limit: int = 8,
           user_id: int = Depends(current_user), conn=Depends(get_conn)):
    return core.search_restaurants(conn, core.get_profile(conn, user_id), q, city, cuisine, max_price,
                                   min_spice, max_spice, max_eta_minutes, only_open, limit)


@router.get("/restaurants/{restaurant_id}/menu")
def menu(restaurant_id: str, user_id: int = Depends(current_user), conn=Depends(get_conn)):
    return core.get_menu(conn, core.get_profile(conn, user_id), restaurant_id)


# ------------------------------------------------------------------- cart

@router.get("/cart")
def cart(user_id: int = Depends(current_user), conn=Depends(get_conn)):
    return core.view_cart(conn, user_id)


@router.post("/cart/items")
def add_item(body: AddItemIn, user_id: int = Depends(current_user), conn=Depends(get_conn)):
    return core.add_to_cart(conn, user_id, body.dish_id, body.quantity)


@router.delete("/cart/items/{dish_id}")
def remove_item(dish_id: str, quantity: int | None = None, user_id: int = Depends(current_user), conn=Depends(get_conn)):
    return core.remove_from_cart(conn, user_id, dish_id, quantity)


@router.delete("/cart")
def clear(user_id: int = Depends(current_user), conn=Depends(get_conn)):
    return core.clear_cart(conn, user_id)


# ----------------------------------------------------------------- orders

@router.post("/orders/preview")
def preview(user_id: int = Depends(current_user), conn=Depends(get_conn)):
    return core.preview_order(conn, user_id)


@router.post("/orders", status_code=201)
def place(body: PlaceIn, user_id: int = Depends(current_user), conn=Depends(get_conn)):
    return core.place_order(conn, user_id, body.confirmation_id, body.high_value_ack, body.user_confirmed)


@router.get("/orders")
def orders(limit: int = 20, user_id: int = Depends(current_user), conn=Depends(get_conn)):
    return {"orders": core.list_orders(conn, user_id, limit)}


@router.get("/orders/{order_id}")
def order(order_id: str, user_id: int = Depends(current_user), conn=Depends(get_conn)):
    return core.track_order(conn, user_id, order_id)


TERMINAL = ("DELIVERED", "CANCELLED")
TRACK_POLL_SECONDS = 1.0
TRACK_MAX_SECONDS = 3 * 60 * 60


@router.get("/orders/{order_id}/stream")
async def order_stream(order_id: str, user_id: int = Depends(current_user)):
    """Live tracking as Server-Sent Events: a `status` event whenever the status or minutes remaining change,
    then `end` once the order is delivered or cancelled. A page that opens it later gets the current state first."""
    def read():
        conn = db.connect()
        try:
            return core.track_order(conn, user_id, order_id)
        finally:
            conn.close()

    first = await anyio.to_thread.run_sync(read)          # raises order_not_found as a normal JSON error

    async def events():
        view, last, waited = first, None, 0.0
        while True:
            key = (view["status"], view["minutes_remaining"], view["can_cancel"])
            if key != last:
                last = key
                yield f"event: status\ndata: {json.dumps(view, ensure_ascii=False)}\n\n"
            if view["status"] in TERMINAL:
                yield "event: end\ndata: {}\n\n"
                return
            if waited >= TRACK_MAX_SECONDS:
                return
            await anyio.sleep(TRACK_POLL_SECONDS)
            waited += TRACK_POLL_SECONDS
            if int(waited) % 15 == 0 and waited == int(waited):
                yield ": keep-alive\n\n"
            try:
                view = await anyio.to_thread.run_sync(read)
            except TwiggyError:
                return

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/orders/{order_id}/cancel")
def cancel(order_id: str, user_id: int = Depends(current_user), conn=Depends(get_conn)):
    return core.cancel_order(conn, user_id, order_id)
