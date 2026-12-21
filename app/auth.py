"""Passwords and bearer tokens.

Passwords: scrypt (memory-hard, in Python's standard library), random salt per user.
Tokens:    random 256-bit strings. We keep only their SHA-256 in the database, so a leaked
           database cannot be used to log in (the same idea as the confirmation_id).
"""
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone

from . import config
from .errors import TwiggyError

_N, _R, _P = 2 ** 14, 8, 1          # scrypt cost: about 16 MB of memory and ~50 ms per check
_DUMMY = None


def _scrypt(password: str, salt: bytes, n=_N, r=_R, p=_P) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32, maxmem=64 * 1024 * 1024)


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${_scrypt(password, salt).hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        got = _scrypt(password, bytes.fromhex(salt), int(n), int(r), int(p))
        return hmac.compare_digest(got, bytes.fromhex(digest))   # constant-time comparison
    except (ValueError, TypeError):
        return False


def unusable_password_hash() -> str:
    """For eval users: a hash of a random secret nobody knows, so password login can never work."""
    return hash_password(secrets.token_urlsafe(32))


def spend_time_like_a_login() -> None:
    """Login for an unknown email still burns one scrypt run, so response time does not reveal
    which emails are registered."""
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_password("not-a-real-password")
    verify_password("wrong", _DUMMY)


def check_password_rules(password) -> str:
    if not isinstance(password, str) or len(password) < config.MIN_PASSWORD_LENGTH:
        raise TwiggyError("invalid_password", f"Password must be at least {config.MIN_PASSWORD_LENGTH} characters.")
    if len(password) > config.MAX_PASSWORD_LENGTH:
        raise TwiggyError("invalid_password", f"Password must be at most {config.MAX_PASSWORD_LENGTH} characters.")
    return password


# ------------------------------------------------------------------ tokens

def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_token(conn, user_id: int, kind: str = "session", now: datetime | None = None) -> str:
    """Create a token, store only its hash, and return the token (the one and only time it is visible)."""
    now = now or datetime.now(timezone.utc)
    token = "tw_" + secrets.token_urlsafe(32)
    with conn:
        conn.execute("INSERT INTO tokens (token_hash, user_id, kind, created_at, expires_at) VALUES (?,?,?,?,?)",
                     (_hash_token(token), user_id, kind, now.isoformat(),
                      (now + timedelta(days=config.TOKEN_TTL_DAYS)).isoformat()))
    return token


def user_for_token(conn, token: str, now: datetime | None = None) -> int | None:
    """The user id behind a token, or None if it is unknown, expired or revoked."""
    now = now or datetime.now(timezone.utc)
    row = conn.execute("SELECT user_id, expires_at FROM tokens WHERE token_hash = ?", (_hash_token(token),)).fetchone()
    if row is None or now >= datetime.fromisoformat(row["expires_at"]):
        return None
    return row["user_id"]


def revoke_token(conn, token: str) -> None:
    with conn:
        conn.execute("DELETE FROM tokens WHERE token_hash = ?", (_hash_token(token),))
