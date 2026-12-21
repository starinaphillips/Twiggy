"""Running on a host with no persistent disk (Render free tier): the database is gone after every restart,
and the app must come back fully working by itself."""
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, demo
from tests.helpers import find_sh

ROOT = Path(__file__).resolve().parent.parent


# --------------------------------------------------- a real restart with the database deleted

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """The real app as a separate process, like a host would run it."""

    def __init__(self, db_path, port):
        self.db_path, self.port = db_path, port
        self.env = {**os.environ, "TWIGGY_DB": str(db_path), "TWIGGY_DEMO_USERS": "1"}   # as a real host runs it
        self.proc = None

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}"

    def start(self):
        self.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(self.port),
                                      "--log-level", "warning"], cwd=ROOT, env=self.env,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        deadline = time.time() + 40
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise AssertionError("server exited early:\n" + self.proc.stdout.read().decode(errors="replace"))
            try:
                if httpx.get(self.base + "/healthz", timeout=2).status_code == 200:
                    return self
            except httpx.HTTPError:
                time.sleep(0.2)
        raise AssertionError("server did not become healthy")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(15)
        if self.proc and self.proc.stdout:
            self.proc.stdout.close()


def delete_database(path: Path):
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)


def mcp_tool_names(base, token):
    r = httpx.post(base + "/mcp", headers={"Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream"},
                   json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 200, r.text
    return [t["name"] for t in r.json()["result"]["tools"]]


def test_deleting_the_database_and_restarting_in_process_brings_everything_back(tmp_path, monkeypatch):
    """Fast version: the app is stopped and started again inside this process, with the database file deleted between."""
    path = tmp_path / "state" / "twiggy.db"
    with start_app(monkeypatch, path) as c:
        before = c.post("/api/eval/token", json={"diet": "veg", "city": "Bangalore"}).json()["token"]
    assert path.exists()
    delete_database(path)
    assert not path.exists()

    with start_app(monkeypatch, path) as c:
        assert c.get("/healthz").json() == {"status": "ok", "restaurants": 120, "dishes": 3000}
        after = c.post("/api/eval/token", json={"diet": "nonveg", "allergens": ["fish"], "city": "Bangalore"})
        assert after.status_code == 200
        token = after.json()["token"]
        r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                   headers={"Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream"})
        assert r.status_code == 200 and len(r.json()["result"]["tools"]) == 11
        assert c.post("/api/auth/login", json={"email": "alice@twiggy.demo", "password": demo.DEMO_PASSWORD}).status_code == 200
        assert c.get("/api/profile", headers={"Authorization": "Bearer " + before}).status_code == 401   # old token died


@pytest.mark.slow
def test_deleting_the_database_and_restarting_a_real_process_brings_everything_back(tmp_path):
    """Same check with a real uvicorn process that is stopped and started again (about 20 seconds)."""
    path = tmp_path / "state" / "twiggy.db"
    server = Server(path, free_port())
    try:
        server.start()
        before = httpx.post(server.base + "/api/eval/token", json={"diet": "veg", "city": "Bangalore"}).json()["token"]
        assert len(mcp_tool_names(server.base, before)) == 11
        server.stop()

        delete_database(path)                          # what a free host does to you on every restart
        assert not path.exists()

        server.start()                                  # restart
        # 1. /healthz: the catalogue was seeded again
        assert httpx.get(server.base + "/healthz").json() == {"status": "ok", "restaurants": 120, "dishes": 3000}
        # 2. a brand new eval token works
        after = httpx.post(server.base + "/api/eval/token",
                           json={"diet": "nonveg", "allergens": ["fish"], "city": "Bangalore"})
        assert after.status_code == 200
        token = after.json()["token"]
        assert httpx.get(server.base + "/api/profile", headers={"Authorization": "Bearer " + token}).status_code == 200
        # 3. MCP tools/list works with it
        assert mcp_tool_names(server.base, token) == [
            "search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order",
            "track_order", "cancel_order", "remove_from_cart", "clear_cart", "get_profile"]
        # 4. the demo logins from the README are back
        login = httpx.post(server.base + "/api/auth/login", json={"email": "alice@twiggy.demo", "password": demo.DEMO_PASSWORD})
        assert login.status_code == 200
        # and the honest consequence: the token from before the restart died with the database
        assert httpx.get(server.base + "/api/profile", headers={"Authorization": "Bearer " + before}).status_code == 401
    finally:
        server.stop()


# ------------------------------------------------------------------ demo logins

def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def start_app(monkeypatch, path, **env):
    monkeypatch.setattr(config, "DB_PATH", str(path))
    monkeypatch.delenv("TWIGGY_RESEED", raising=False)
    monkeypatch.setenv("TWIGGY_DEMO_USERS", "1")            # the default in real life; conftest turns it off elsewhere
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    from app.main import app
    return TestClient(app)


def login(client, email, password=demo.DEMO_PASSWORD):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def test_every_demo_login_works_with_its_documented_profile(tmp_path, monkeypatch):
    with start_app(monkeypatch, tmp_path / "d.db") as c:
        profiles = {}
        for email, _ in demo.DEMO_USERS:
            r = login(c, email)
            assert r.status_code == 200, email
            profiles[email] = r.json()["user"]
        alice, bob, carol, dan = (profiles[e] for e, _ in demo.DEMO_USERS)
        assert (alice["diet"], alice["known_allergens"], alice["city"], alice["budget"]) == ("veg", ["peanut"], "Bengaluru", 400)
        assert (bob["diet"], bob["known_allergens"], bob["city"]) == ("nonveg", ["shellfish"], "Mumbai")
        assert (carol["diet"], carol["known_allergens"]) == ("jain", ["dairy", "gluten"])      # "milk" understood as dairy
        assert (dan["diet"], dan["unknown_allergens"], dan["lat"]) == ("eggetarian", ["fish", "sesame seeds"], 18.5204)
        assert login(c, "alice@twiggy.demo", "wrong-password").status_code == 401


def test_readme_lists_exactly_the_demo_logins_the_code_creates():
    text = read("README.md")
    assert demo.DEMO_PASSWORD in text
    for email, profile in demo.DEMO_USERS:
        row = next((l for l in text.splitlines() if f"`{email}`" in l), None)
        assert row, f"{email} is missing from the README"
        assert profile["diet"] in row and profile["city"] in row and f"₹{profile['budget']}" in row, row
    listed = set(re.findall(r"`([\w.]+@twiggy\.demo)`", text))
    assert listed == {e for e, _ in demo.DEMO_USERS}


def test_demo_logins_are_not_duplicated_and_keep_their_data_across_boots(tmp_path, monkeypatch):
    path = tmp_path / "d2.db"
    with start_app(monkeypatch, path) as c:
        token = login(c, "alice@twiggy.demo").json()["token"]
        c.post("/api/cart/items", json={"dish_id": "D0003"}, headers={"Authorization": "Bearer " + token})   # Rava Upma
    with start_app(monkeypatch, path) as c:                                         # reboot, database kept
        raw = sqlite3.connect(path)
        assert raw.execute("SELECT COUNT(*) FROM users WHERE email LIKE '%@twiggy.demo'").fetchone()[0] == 4
        raw.close()
        assert c.get("/api/cart", headers={"Authorization": "Bearer " + token}).json()["item_count"] == 1


def test_a_changed_demo_password_is_put_back_and_demo_users_can_be_switched_off(tmp_path, monkeypatch):
    path = tmp_path / "d3.db"
    with start_app(monkeypatch, path) as c:
        token = login(c, "bob@twiggy.demo").json()["token"]
        c.put("/api/profile", json={"budget": 111}, headers={"Authorization": "Bearer " + token})
    raw = sqlite3.connect(path)
    raw.execute("UPDATE users SET password_hash = 'scrypt$bogus' WHERE email = 'bob@twiggy.demo'")
    raw.commit()
    raw.close()
    with start_app(monkeypatch, path) as c:
        r = login(c, "bob@twiggy.demo")
        assert r.status_code == 200 and r.json()["user"]["budget"] == 111          # password restored, profile untouched

    with start_app(monkeypatch, tmp_path / "off.db", TWIGGY_DEMO_USERS="0") as c:
        assert login(c, "alice@twiggy.demo").status_code == 401


# ------------------------------------------------------ where the entrypoint puts the database

needs_sh = pytest.mark.skipif(find_sh() is None or getattr(os, "geteuid", lambda: 1)() == 0,
                              reason="needs a POSIX sh and a non-root user")


def run_entrypoint(env_extra, remove=()):
    env = {k: v for k, v in os.environ.items() if k not in remove}
    env.update(env_extra)
    env["PATH"] = str(Path(find_sh()).parent) + os.pathsep + env.get("PATH", "")   # so `id` etc. are found (Git sh on Windows)
    return subprocess.run([find_sh(), str(ROOT / "docker-entrypoint.sh"), "sh", "-c", 'echo "DB=$TWIGGY_DB"'],
                          capture_output=True, text=True, env=env, cwd=ROOT)


@needs_sh
def test_entrypoint_without_a_data_folder_uses_tmp_and_says_it_is_ephemeral(tmp_path):
    r = run_entrypoint({"TWIGGY_VOLUME_DIR": (tmp_path / "no-such-volume").as_posix()}, remove=("TWIGGY_DB",))
    assert r.returncode == 0, r.stderr
    assert "DB=/tmp/twiggy.db" in r.stdout
    assert "ephemeral" in r.stderr and "lost" in r.stderr


@needs_sh
def test_entrypoint_with_a_data_folder_uses_it(tmp_path):
    vol = tmp_path / "vol"
    vol.mkdir()
    r = run_entrypoint({"TWIGGY_VOLUME_DIR": vol.as_posix()}, remove=("TWIGGY_DB",))
    assert r.returncode == 0, r.stderr
    assert f"DB={vol.as_posix()}/twiggy.db" in r.stdout and "ephemeral" not in r.stderr


@needs_sh
def test_entrypoint_respects_an_explicit_database_path(tmp_path):
    r = run_entrypoint({"TWIGGY_DB": "/somewhere/else/x.db", "TWIGGY_VOLUME_DIR": tmp_path.as_posix()})
    assert r.returncode == 0 and "DB=/somewhere/else/x.db" in r.stdout


@needs_sh
def test_entrypoint_finds_the_folder_part_of_the_path_without_dirname():
    script = (ROOT / "docker-entrypoint.sh").read_text(encoding="utf-8")
    snippet = script[script.index('DIR="${TWIGGY_DB%/*}"'):script.index('if [ "$(id -u)"')]
    cases = {"/data/twiggy.db": "/data", "/twiggy.db": "/", "twiggy.db": ".", "/a/b/c.db": "/a/b"}
    program = "\n".join(f'TWIGGY_DB="{p}"\n{snippet}\necho "$DIR"' for p in cases)       # one shell run for all cases
    r = subprocess.run([find_sh(), "-c", program], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == list(cases.values()), r.stdout


def test_entrypoint_never_takes_ownership_of_shared_folders_and_skips_chown_for_tmp():
    text = read("docker-entrypoint.sh")
    assert "/tmp/twiggy.db" in text
    case_block = re.search(r'case "\$DIR" in\s*(/\|/tmp\|/var/tmp\)\s*;;.*?)\*\)', text, re.S)
    assert case_block, "the /tmp case must come first and do nothing"
    assert "chown" not in case_block.group(1)
    assert "chown -R" not in text                       # only the folder and the database files, never a recursive take-over


# ------------------------------------------------------------------ render.yaml

def test_render_blueprint():
    y = read("render.yaml")
    assert re.search(r"^\s*- type: web$", y, re.M)
    assert re.search(r"^\s*runtime: docker$", y, re.M) and re.search(r"^\s*plan: free$", y, re.M)
    assert re.search(r"^\s*healthCheckPath: /healthz$", y, re.M)
    assert re.search(r"^\s*dockerfilePath: \./Dockerfile$", y, re.M)
    assert not re.search(r"^\s*disk:", y, re.M) and not re.search(r"^\s*- key: TWIGGY_DB", y, re.M)   # no disk, no forced path
    for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        block = re.search(rf"- key: {key}\n(\s+.*\n)", y)
        assert block and "sync: false" in block.group(1), f"{key} must be entered in the dashboard, not stored in git"
    assert not re.search(r"value:\s*['\"]?(sk-|gsk_)", y)
