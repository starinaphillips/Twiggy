"""Shared test helpers (not a test module)."""
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app import core
from app.errors import TwiggyError

T0 = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
CLOSED = ["R013", "R026", "R039", "R052", "R065", "R078", "R091", "R104", "R117"]

def find_sh():
    """A POSIX shell for testing shell scripts: on PATH, or the one that ships with Git for Windows."""
    for candidate in (shutil.which("sh"), r"C:\Program Files\Git\usr\bin\sh.exe", r"C:\Program Files\Git\bin\sh.exe"):
        if candidate and Path(candidate).exists():
            return candidate
    return None


_n = [0]


def first_dish(rid: str) -> str:
    return f"D{(int(rid[1:]) - 1) * 25 + 1:04d}"


def mk(conn, **profile):
    """A new user with a profile. Defaults: nonveg, no allergens, city Bengaluru."""
    _n[0] += 1
    uid = core.create_user(conn, f"user{_n[0]}@example.com", "x", now=T0)
    profile.setdefault("diet", "nonveg")
    profile.setdefault("city", "Bengaluru")
    core.set_profile(conn, uid, **profile)
    return uid


def code(fn, *a, **kw):
    """Call fn, expect a TwiggyError, return its code."""
    with pytest.raises(TwiggyError) as e:
        fn(*a, **kw)
    return e.value.code
