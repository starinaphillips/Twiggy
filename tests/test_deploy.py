"""Deploy readiness: restarts keep data, /healthz works, and the Docker/Railway files are consistent.
Docker itself is not available where this was written, so the static checks below stand in for a build."""
import json
import os
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import catalog, config, db
from tests.helpers import find_sh

ROOT = Path(__file__).resolve().parent.parent


def start(monkeypatch, path, reseed=False):
    monkeypatch.setattr(config, "DB_PATH", str(path))
    if reseed:
        monkeypatch.setenv("TWIGGY_RESEED", "1")
    else:
        monkeypatch.delenv("TWIGGY_RESEED", raising=False)
    from app.main import app
    return TestClient(app)


# ---------------------------------------------------------------- /healthz

def test_healthz_returns_counts(tmp_path, monkeypatch):
    with start(monkeypatch, tmp_path / "h.db") as c:
        for path in ("/healthz", "/health"):
            r = c.get(path)
            assert r.status_code == 200
            assert r.json() == {"status": "ok", "restaurants": 120, "dishes": 3000}


def test_healthz_is_503_when_the_database_is_empty_or_gone(tmp_path, monkeypatch):
    with start(monkeypatch, tmp_path / "h2.db") as c:
        raw = sqlite3.connect(tmp_path / "h2.db")
        raw.execute("PRAGMA foreign_keys = OFF")
        raw.execute("DELETE FROM dishes"); raw.execute("DELETE FROM restaurants"); raw.commit(); raw.close()
        r = c.get("/healthz")
        assert r.status_code == 503 and r.json()["status"] == "error"
        monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "no" / "such" / "dir" / "x.db"))
        assert c.get("/healthz").status_code == 503


# ------------------------------------------------- restarts keep users and orders

def test_restart_keeps_users_orders_and_does_not_reseed(tmp_path, monkeypatch):
    path = tmp_path / "persist.db"
    with start(monkeypatch, path) as c:
        token = c.post("/api/eval/token", json={"diet": "nonveg", "city": "Bangalore", "allergens": ["fish"]}).json()["token"]
        h = {"Authorization": "Bearer " + token}
        c.post("/api/cart/items", json={"dish_id": "D0001"}, headers=h)
        cid = c.post("/api/orders/preview", headers=h).json()["confirmation_id"]
        order_id = c.post("/api/orders", json={"confirmation_id": cid}, headers=h).json()["order_id"]
    # someone edits a price in the live database
    raw = sqlite3.connect(path); raw.execute("UPDATE dishes SET price = 999 WHERE id = 'D0001'"); raw.commit(); raw.close()

    with start(monkeypatch, path) as c:                       # the server "restarts"
        h = {"Authorization": "Bearer " + token}               # same token still works
        assert c.get("/api/profile", headers=h).json()["unknown_allergens"] == ["fish"]
        assert [o["order_id"] for o in c.get("/api/orders", headers=h).json()["orders"]] == [order_id]
        assert c.get("/healthz").json()["dishes"] == 3000
    check = sqlite3.connect(path)
    assert check.execute("SELECT price FROM dishes WHERE id = 'D0001'").fetchone()[0] == 999   # catalogue left alone
    check.close()


def test_reseed_flag_reloads_the_catalogue_but_keeps_users_and_orders(tmp_path, monkeypatch):
    path = tmp_path / "reseed.db"
    with start(monkeypatch, path) as c:
        token = c.post("/api/eval/token", json={"diet": "nonveg", "city": "Bangalore"}).json()["token"]
        h = {"Authorization": "Bearer " + token}
        c.post("/api/cart/items", json={"dish_id": "D0001"}, headers=h)
        cid = c.post("/api/orders/preview", headers=h).json()["confirmation_id"]
        c.post("/api/orders", json={"confirmation_id": cid}, headers=h)
    raw = sqlite3.connect(path); raw.execute("UPDATE dishes SET price = 999 WHERE id = 'D0001'"); raw.commit(); raw.close()

    with start(monkeypatch, path, reseed=True) as c:
        h = {"Authorization": "Bearer " + token}
        assert len(c.get("/api/orders", headers=h).json()["orders"]) == 1
        assert c.get("/api/profile", headers=h).status_code == 200
    check = sqlite3.connect(path)
    assert check.execute("SELECT price FROM dishes WHERE id = 'D0001'").fetchone()[0] == 343   # reloaded
    assert check.execute("SELECT unit_price FROM order_items").fetchone()[0] == 343           # history intact
    check.close()


def test_seed_if_empty(tmp_path):
    conn = db.connect(str(tmp_path / "s.db")); db.init_db(conn)
    assert catalog.seed_if_empty(conn) == (120, 3000, True)
    assert catalog.seed_if_empty(conn) == (120, 3000, False)
    conn.execute("UPDATE dishes SET price = 5 WHERE id = 'D0001'"); conn.commit()
    assert catalog.seed_if_empty(conn)[2] is False
    assert conn.execute("SELECT price FROM dishes WHERE id='D0001'").fetchone()[0] == 5
    assert catalog.seed_if_empty(conn, force=True)[2] is True
    assert conn.execute("SELECT price FROM dishes WHERE id='D0001'").fetchone()[0] == 343
    conn.close()


def test_database_folder_is_created_if_missing(tmp_path, monkeypatch):
    deep = tmp_path / "data" / "volume" / "twiggy.db"
    with start(monkeypatch, deep) as c:
        assert c.get("/healthz").status_code == 200
    assert deep.exists()


def test_unwritable_database_path_gives_a_clear_startup_error(tmp_path, monkeypatch):
    blocker = tmp_path / "iam-a-file"
    blocker.write_text("x")
    with pytest.raises(RuntimeError, match="TWIGGY_DB"):
        with start(monkeypatch, blocker / "twiggy.db"):
            pass


# ------------------------------------------------- the files that make the deploy

def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_dockerfile_reads_port_uses_volume_path_and_runs_the_entrypoint():
    d = read("Dockerfile")
    assert d.splitlines()[0] == "FROM python:3.13-slim"
    assert "${PORT:-8000}" in d and "0.0.0.0" in d and "exec uvicorn" in d
    # the database location is chosen at start-up by the entrypoint, so a missing /data (no disk) cannot break the image
    assert "ENV TWIGGY_DB" not in d and "mkdir -p /data" not in d
    assert 'ENTRYPOINT ["docker-entrypoint.sh"]' in d
    assert "useradd" in d and "--workers" not in d
    assert not re.search(r"^\s*VOLUME\b", d, re.M), "Railway rejects the VOLUME keyword"
    assert "requirements.txt" in d and ".env" not in d.replace(".env.example", "")


def test_every_file_the_dockerfile_copies_exists_and_is_not_ignored():
    ignore = read(".dockerignore").split()
    for line in read("Dockerfile").splitlines():
        m = re.match(r"COPY\s+(\S+)\s+\S+", line)
        if m:
            src = m.group(1)
            assert (ROOT / src).exists(), f"Dockerfile copies {src} but it does not exist"
            assert src not in ignore and src.rstrip("/") not in ignore, f"{src} is in .dockerignore"


def test_entrypoint_script_is_valid_and_has_unix_line_endings():
    raw = (ROOT / "docker-entrypoint.sh").read_bytes()
    assert raw.startswith(b"#!/bin/sh\n") and b"\r" not in raw
    text = raw.decode("utf-8")
    assert "set -e" in text and 'exec setpriv --reuid=twiggy' in text and 'exec "$@"' in text
    assert "TWIGGY_DB" in text
    sh = find_sh()
    if sh:                                                    # syntax check, when a POSIX shell is installed
        assert subprocess.run([sh, "-n", str(ROOT / "docker-entrypoint.sh")]).returncode == 0


@pytest.mark.skipif(find_sh() is None or (getattr(os, "geteuid", lambda: 1)() == 0), reason="needs sh and a non-root user")
def test_entrypoint_runs_the_command_it_is_given(tmp_path):
    env = {**os.environ, "TWIGGY_DB": (tmp_path / "vol" / "t.db").as_posix(),
           "PATH": str(Path(find_sh()).parent) + os.pathsep + os.environ.get("PATH", "")}
    r = subprocess.run([find_sh(), str(ROOT / "docker-entrypoint.sh"), "echo", "started ok"],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0 and "started ok" in r.stdout


def test_railway_config_points_at_healthz_with_one_replica():
    cfg = json.loads(read("railway.json"))
    assert cfg["build"] == {"builder": "DOCKERFILE", "dockerfilePath": "Dockerfile"}
    assert cfg["deploy"]["healthcheckPath"] == "/healthz" and cfg["deploy"]["numReplicas"] == 1


def test_requirements_are_pinned():
    lines = [l.strip() for l in read("requirements.txt").splitlines() if l.strip() and not l.startswith("#")]
    assert lines and all("==" in l for l in lines), lines
    assert any(l.startswith("mcp==2.") for l in lines)


def test_env_example_documents_every_deploy_variable_and_holds_no_secrets():
    text = read(".env.example")
    for var in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "SIM_SPEED", "TWIGGY_DB", "PORT"):
        assert re.search(rf"^#?\s*{var}=", text, re.M), f"{var} is not documented in .env.example"
    assert re.search(r"^LLM_API_KEY=$", text, re.M)          # empty on purpose
    assert re.search(r"^LLM_MODEL=$", text, re.M)


def test_secrets_and_databases_are_never_committed():
    for name in (".gitignore", ".dockerignore"):
        text = read(name)
        assert ".env" in text.split(), name
    assert "*.db" in read(".gitignore").split()
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    if tracked:
        assert ".env" not in tracked and not [t for t in tracked if t.endswith(".db")]
        pattern = re.compile(r"sk-[A-Za-z0-9_\-]{20,}|gsk_[A-Za-z0-9]{20,}|api[_-]?key\s*[=:]\s*['\"][A-Za-z0-9_\-]{16,}['\"]", re.I)
        for t in tracked:
            p = ROOT / t
            if p.suffix in {".py", ".md", ".json", ".sh", ".txt", ".yml", ".example", ""} and p.is_file() and "data/raw" not in t:
                assert not pattern.search(p.read_text(encoding="utf-8", errors="ignore")), f"looks like a secret in {t}"
