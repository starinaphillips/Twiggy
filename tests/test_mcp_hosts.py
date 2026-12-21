"""MCP_ALLOWED_HOSTS: by default any Host header is fine; set it and only those hosts get through.
(In its own module because it starts its own app lifespan, and the live-server tests share the app object.)"""
import pytest
from fastapi.testclient import TestClient

from app import config

LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def call(client, token, host):
    return client.post("/mcp", json=LIST, headers={"Authorization": "Bearer " + token, "Host": host,
                                                    "Accept": "application/json, text/event-stream"})


def test_default_allows_any_host(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "h1.db"))
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    from app.main import app
    with TestClient(app) as c:
        token = c.post("/api/eval/token", json={}).json()["token"]
        for host in ("localhost", "evil.example.com", "twiggy.fly.dev"):
            assert call(c, token, host).status_code == 200, host


def test_env_var_restricts_hosts(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "h2.db"))
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "app.example.com, other.example.com")
    from app.main import app
    with TestClient(app) as c:
        token = c.post("/api/eval/token", json={}).json()["token"]
        assert call(c, token, "app.example.com").status_code == 200
        assert call(c, token, "other.example.com").status_code == 200
        bad = call(c, token, "evil.example.com")
        assert bad.status_code in (400, 403, 421) and "tools" not in bad.text
        assert c.get("/health").status_code == 200                      # only /mcp is restricted


def test_star_means_no_restriction(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "h3.db"))
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "*")
    from app.main import app
    with TestClient(app) as c:
        token = c.post("/api/eval/token", json={}).json()["token"]
        assert call(c, token, "anything.example.org").status_code == 200
