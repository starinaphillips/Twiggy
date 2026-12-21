import pytest

from app import catalog, db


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
