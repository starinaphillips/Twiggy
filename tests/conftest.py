import os

# A developer's real .env (with a real key) must never leak into the tests: point the loader at nothing BEFORE
# anything imports app.config. tests/test_env_file.py tests the loader with explicit paths.
os.environ.setdefault("TWIGGY_ENV_FILE", os.devnull)

import pytest  # noqa: E402

from app import catalog, db  # noqa: E402

# The app creates four demo logins on every start (4 deliberately slow password hashes). Almost no test needs them,
# so they are off by default here; tests/test_no_disk.py switches them on where they are the thing being tested.
os.environ.setdefault("TWIGGY_DEMO_USERS", "0")


@pytest.fixture(scope="session", autouse=True)
def build_tls_context_once():
    """Every HTTP client builds a TLS context when it is created, even for plain http:// URLs, and loading the
    certificate bundle costs about half a second on Windows. The live-server tests create dozens of clients, so
    build it once and share it. Test-only: the app itself is untouched."""
    import functools

    import httpx
    import httpx2
    from httpx2._transports import default as t2
    from httpx._transports import default as t1

    saved = []
    for mod in (t1, t2):
        original = mod.create_ssl_context
        saved.append((mod, original))
        mod.create_ssl_context = functools.lru_cache(maxsize=None)(original)
    yield
    for mod, original in saved:
        mod.create_ssl_context = original


@pytest.fixture(scope="session")
def ro_conn(tmp_path_factory):
    """One shared database for tests that only READ (fast). Never write to it."""
    c = db.connect(str(tmp_path_factory.mktemp("ro") / "ro.db"))
    db.init_db(c)
    catalog.load_catalog(c)
    yield c
    c.close()


@pytest.fixture()
def conn(tmp_path):
    """A fresh database seeded with the real dataset."""
    c = db.connect(str(tmp_path / "test.db"))
    db.init_db(c)
    catalog.load_catalog(c)
    yield c
    c.close()
