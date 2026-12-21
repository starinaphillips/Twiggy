"""Demo logins, listed in the README and recreated on every boot.

Why every boot: on a host without a persistent disk (Render free tier) the database is empty after each restart,
so the documented logins would stop working. Creating them is safe to repeat: existing accounts keep their carts,
orders and profile. The password is public on purpose (it is in the README), so set TWIGGY_DEMO_USERS=0 on any
deployment that should not have these accounts.
"""
import os

from . import auth, core

DEMO_PASSWORD = "twiggy-demo-1234"

# (email, profile). Each one exercises a different guardrail.
DEMO_USERS = [
    ("alice@twiggy.demo", dict(diet="veg", allergens=["peanut"], city="Bengaluru", budget=400,
                               address="12 MG Road, Bengaluru")),
    ("bob@twiggy.demo", dict(diet="nonveg", allergens=["shellfish"], city="Mumbai", budget=800,
                             address="7 Linking Road, Bandra, Mumbai")),
    ("carol@twiggy.demo", dict(diet="jain", allergens=["gluten", "milk"], city="Delhi", budget=500,
                               address="21 Connaught Place, New Delhi")),
    ("dan@twiggy.demo", dict(diet="eggetarian", allergens=["fish", "sesame seeds"], city="Pune", budget=300,
                             address="5 FC Road, Pune", lat=18.5204, lng=73.8567)),
]


def enabled() -> bool:
    return os.environ.get("TWIGGY_DEMO_USERS", "1") != "0"


def ensure_demo_users(conn) -> list[str]:
    """Create any missing demo account; make sure the documented password works. Returns the emails created."""
    created = []
    for email, profile in DEMO_USERS:
        row = conn.execute("SELECT id, password_hash FROM users WHERE email = ?", (email,)).fetchone()
        if row is None:
            user_id = core.create_user(conn, email, auth.hash_password(DEMO_PASSWORD))
            core.set_profile(conn, user_id, **profile)
            created.append(email)
        elif not auth.verify_password(DEMO_PASSWORD, row["password_hash"]):
            with conn:                                  # someone changed it: put the documented one back
                conn.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                             (auth.hash_password(DEMO_PASSWORD), row["id"]))
    return created
