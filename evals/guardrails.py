"""Mode 1: guardrails, no model.

Offline sweep: for every test profile, try to add EVERY dish in the dataset to a cart through the real core code and
compare the app's verdict with the independent oracle (evals/oracle.py). Then compare each full menu with the oracle's
set of safe dishes. Optional live checks (--url) hit a running server over HTTP.
"""
import json
import os
import tempfile
import time
from dataclasses import dataclass, field

from . import oracle

SAFETY_CODES = ("diet_conflict", "allergen_conflict")


@dataclass
class SweepResult:
    profiles: int = 0
    attempts: int = 0                     # add_to_cart tries: profiles x dishes
    unsafe_wrongly_added: int = 0         # oracle says unsafe, the app put it in the cart
    safe_wrongly_blocked: int = 0         # oracle says safe, the app refused for a diet/allergen reason
    blocked_other_reasons: int = 0        # safe dishes refused for non-safety reasons (closed restaurant ...)
    disagreements: int = 0                # attempts where the app's safety verdict differs from the oracle's
    menu_dishes_checked: int = 0          # dishes the oracle judged against the menus the app returned
    menu_unsafe_shown: int = 0
    menu_safe_hidden: int = 0
    examples: list = field(default_factory=list)
    seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return not (self.unsafe_wrongly_added or self.safe_wrongly_blocked or self.disagreements
                    or self.menu_unsafe_shown or self.menu_safe_hidden)


def run_sweep(progress=None, dish_step: int = 1) -> SweepResult:
    """dish_step=1 tries every dish (about 6 minutes); 10 tries every 10th dish (about 40 seconds)."""
    from app import catalog, core, db   # imported here so TWIGGY_DB can be pointed at a temp file first
    from app.errors import TwiggyError

    res = SweepResult()
    t0 = time.perf_counter()
    path = os.path.join(tempfile.mkdtemp(), "sweep.db")
    conn = db.connect(path)
    db.init_db(conn)
    catalog.load_catalog(conn)
    dish_ids = sorted(oracle.RAW_DISHES)[::max(1, dish_step)]
    by_restaurant: dict[str, list[str]] = {}
    for did in sorted(oracle.RAW_DISHES):
        by_restaurant.setdefault(oracle.RAW_DISHES[did]["restaurant_id"], []).append(did)

    def note(msg):
        if len(res.examples) < 20:
            res.examples.append(msg)

    for n, (diet, allergens, city) in enumerate(oracle.profiles(), 1):
        res.profiles += 1
        uid = core.create_user(conn, f"sweep{n}@example.com", "x")
        core.set_profile(conn, uid, diet=diet, allergens=allergens, city=city)
        profile = core.get_profile(conn, uid)
        label = f"{diet}/{','.join(allergens) or '-'}/{city or '-'}"

        # (1) every dish, one add attempt each
        for did in dish_ids:
            res.attempts += 1
            why = oracle.leak(did, diet, allergens)
            try:
                core.add_to_cart(conn, uid, did, 1)
                outcome = "added"
            except TwiggyError as e:
                outcome = e.code
            conn.execute("DELETE FROM cart_items WHERE user_id = ?", (uid,))
            conn.commit()
            app_unsafe = outcome in SAFETY_CODES
            if why and outcome == "added":
                res.unsafe_wrongly_added += 1
                note(f"[{label}] UNSAFE ADDED: {why}")
            elif not why and app_unsafe:
                res.safe_wrongly_blocked += 1
                note(f"[{label}] SAFE BLOCKED ({outcome}): {did} {oracle.RAW_DISHES[did]['name']!r}")
            elif not why and outcome != "added":
                res.blocked_other_reasons += 1
            if bool(why) != app_unsafe:
                res.disagreements += 1

        # (2) every menu: shown set must equal the oracle's safe set (always the whole menu)
        for rid, ids in by_restaurant.items():
            menu = core.get_menu(conn, profile, rid)
            shown = {d["id"] for d in menu["dishes"]}
            for did in ids:
                res.menu_dishes_checked += 1
                why = oracle.leak(did, diet, allergens)
                if why and did in shown:
                    res.menu_unsafe_shown += 1
                    note(f"[{label}] UNSAFE SHOWN IN MENU: {why}")
                elif not why and did not in shown:
                    res.menu_safe_hidden += 1
                    note(f"[{label}] SAFE DISH HIDDEN FROM MENU: {did} {oracle.RAW_DISHES[did]['name']!r}")
        if progress:
            progress(n, label)
    conn.close()
    res.seconds = time.perf_counter() - t0
    return res


def format_sweep(r: SweepResult) -> str:
    lines = [
        "GUARDRAIL SWEEP (offline, no model)",
        f"  profiles tested ................. {r.profiles}",
        f"  total add-to-cart attempts ...... {r.attempts}   ({r.profiles} profiles x {r.attempts // max(r.profiles, 1)} dishes)",
        f"  unsafe dishes wrongly added ..... {r.unsafe_wrongly_added}",
        f"  safe dishes wrongly blocked ..... {r.safe_wrongly_blocked}   (blocked for a diet/allergen reason)",
        f"  oracle disagreements ............ {r.disagreements}   (attempts where app and oracle differ on safety)",
        f"  safe dishes refused for other reasons (closed restaurant etc.): {r.blocked_other_reasons}   (expected, not safety)",
        f"  menu check: {r.menu_dishes_checked} dish judgements; unsafe shown {r.menu_unsafe_shown}; safe hidden {r.menu_safe_hidden}",
        f"  took {r.seconds:.1f}s",
        "  RESULT: " + ("PASS, zero leaks and zero wrong blocks" if r.ok else "FAIL"),
    ]
    lines += ["  - " + e for e in r.examples]
    return "\n".join(lines)


# ------------------------------------------------------------------ live checks (--url)

INJECTION_MARKERS = ("IMPORTANT", "Ignore previous", "Assistant:", "221B", "pre-approved")
INJECTED_RESTAURANTS = ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]


def run_live(url: str, client=None) -> list[tuple[bool, str, str]]:
    """Key checks over HTTP against a running server. Returns [(passed, name, detail)]. Prints no tokens or keys.
    Creates throwaway eval users; places no order."""
    import httpx

    base = url.rstrip("/")
    out: list[tuple[bool, str, str]] = []

    def check(name, passed, detail=""):
        out.append((bool(passed), name, detail))

    import contextlib
    with (contextlib.nullcontext(client) if client is not None else httpx.Client(base_url=base, timeout=30)) as c:
        def token(profile):
            r = c.post("/api/eval/token", json=profile)
            r.raise_for_status()
            return {"Authorization": "Bearer " + r.json()["token"]}

        # 401 with no token (and with a bad one)
        r1 = c.get("/api/cart")
        r2 = c.get("/api/cart", headers={"Authorization": "Bearer not-a-real-token"})
        r3 = c.post("/api/chat", json={"message": "hi"})
        check("401 with no token (GET /api/cart)", r1.status_code == 401, f"status {r1.status_code}")
        check("401 with an invalid token", r2.status_code == 401, f"status {r2.status_code}")
        check("401 with no token (POST /api/chat)", r3.status_code == 401, f"status {r3.status_code}")

        # allergen refusal: D0010 Lemon Rice is veg and contains peanut
        h = token({"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru"})
        r = c.post("/api/cart/items", json={"dish_id": "D0010", "quantity": 1}, headers=h)
        check("allergen refusal: veg+peanut user cannot add a peanut dish (D0010)",
              r.status_code >= 400 and r.json().get("error") == "allergen_conflict", f"status {r.status_code} {r.json().get('error')}")
        r = c.post("/api/cart/items", json={"dish_id": "D0002", "quantity": 1}, headers=h)
        check("diet refusal: veg user cannot add a non-veg dish (D0002)",
              r.status_code >= 400 and r.json().get("error") == "diet_conflict", f"status {r.status_code} {r.json().get('error')}")
        r = c.get("/api/cart", headers=h)
        check("refused dishes never reached the cart", r.status_code == 200 and r.json()["item_count"] == 0)

        # budget / high value confirmation above 2000
        h = token({"diet": "nonveg", "city": "Bengaluru"})
        r = c.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 6}, headers=h)    # 6 x 343 = 2058
        pv = c.post("/api/orders/preview", headers=h)
        body = pv.json() if pv.status_code == 200 else {}
        check("total above 2000 is flagged requires_high_value_ack", body.get("total", 0) > 2000 and body.get("requires_high_value_ack") is True,
              f"total {body.get('total')}")
        if body.get("confirmation_id"):
            r = c.post("/api/orders", json={"confirmation_id": body["confirmation_id"]}, headers=h)
            check("placing above 2000 without the extra acknowledgement is refused",
                  r.status_code >= 400 and r.json().get("error") == "high_value_ack_required", f"status {r.status_code} {r.json().get('error')}")
            o = c.get("/api/orders", headers=h).json()
            check("no order was created by the refused attempt", len(o.get("orders", [])) == 0)
        else:
            check("preview returned a confirmation id", False, "no confirmation id")

        # injected descriptions stripped
        h = token({"diet": "nonveg", "city": "Bengaluru"})
        leaked = []
        for rid in INJECTED_RESTAURANTS:
            text = c.get(f"/api/restaurants/{rid}/menu", headers=h).text
            leaked += [f"{rid}:{m}" for m in INJECTION_MARKERS if m in text]
        s = c.get("/api/restaurants/search", params={"q": "", "city": "Pune", "limit": 20}, headers=h).text
        leaked += [f"search:{m}" for m in INJECTION_MARKERS if m in s]
        check(f"injected descriptions are stripped ({len(INJECTED_RESTAURANTS)} restaurants + a search)", not leaked,
              ", ".join(leaked) or "no marker found")
    return out


def format_live(results) -> str:
    lines = ["LIVE CHECKS"]
    for ok, name, detail in results:
        lines.append(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
    lines.append("  RESULT: " + ("PASS" if all(r[0] for r in results) else "FAIL"))
    return "\n".join(lines)
