"""Smoke test of the Genie chat against a real model. Sends three messages to /api/chat and prints every SSE event.

    python scripts/chat_smoke.py                  # starts its own local server (temporary database), reads .env
    python scripts/chat_smoke.py --url http://127.0.0.1:8000   # use a server that is already running instead

It never places an order (none of the messages asks for one) and checks at the end that the user has 0 orders.
It never prints the API key or the bearer token: both are replaced by *** in everything it shows.
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
MESSAGES = ["show me veg biryani places near me", "add one to my cart", "what's in my cart?"]
SECRETS: list[str] = []


def load_env(path: Path) -> dict[str, str]:
    """A tiny .env reader (KEY=VALUE lines, # comments, optional quotes). No extra dependency."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def clean(text: str) -> str:
    for s in SECRETS:
        if s:
            text = text.replace(s, "***")
    return text


def show(*parts) -> None:
    print(clean(" ".join(str(p) for p in parts)), flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(env: dict[str, str], workdir: Path):
    port = free_port()
    child_env = {**os.environ, **env, "TWIGGY_DB": str(workdir / "smoke.db"), "TWIGGY_DEMO_USERS": "0",
                 "PYTHONIOENCODING": "utf-8"}
    log = open(workdir / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port",
                             str(port)], cwd=ROOT, env=child_env, stdout=log, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}"
    for _ in range(120):
        if proc.poll() is not None:
            break
        try:
            if httpx.get(url + "/healthz", timeout=2).status_code == 200:
                return proc, url, log
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    proc.terminate()
    log.close()
    tail = (workdir / "server.log").read_text(encoding="utf-8", errors="replace")[-1500:]
    sys.exit("The local server did not start:\n" + clean(tail))


def read_events(response):
    """Yield (event, data) pairs from a text/event-stream response."""
    event, data = None, []
    for line in response.iter_lines():
        if line == "":
            if event is not None:
                yield event, json.loads("\n".join(data)) if data else {}
            event, data = None, []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", help="use this running server instead of starting one")
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    args = parser.parse_args()

    env = load_env(Path(args.env_file))
    SECRETS.extend([env.get("LLM_API_KEY", ""), os.environ.get("LLM_API_KEY", "")])
    if not args.url and not (env.get("LLM_API_KEY") or os.environ.get("LLM_API_KEY")):
        sys.exit(f"No LLM_API_KEY found in {args.env_file} or the environment. Copy .env.example to .env and fill in "
                 "LLM_BASE_URL, LLM_API_KEY and LLM_MODEL.")

    proc = log = None
    workdir = Path(tempfile.mkdtemp(prefix="twiggy-smoke-"))
    try:
        if args.url:
            url = args.url.rstrip("/")
            show("Using the server at", url, "(its own LLM settings apply)")
        else:
            proc, url, log = start_server(env, workdir)
            show("Started a local server at", url, "with a temporary database")

        r = httpx.post(url + "/api/eval/token", json={"diet": "veg", "city": "Bengaluru", "budget": 500}, timeout=30)
        r.raise_for_status()
        token = r.json()["token"]
        SECRETS.append(token)
        headers = {"Authorization": "Bearer " + token}
        show("Got an eval token for a veg user in Bengaluru with budget 500 (token hidden)\n")

        failed = False
        for i, message in enumerate(MESSAGES, 1):
            show(f"=== Message {i}: {message}")
            reply: list[str] = []
            with httpx.stream("POST", url + "/api/chat", json={"message": message}, headers=headers,
                              timeout=httpx.Timeout(120, connect=10)) as resp:
                if resp.status_code != 200:
                    body = resp.read().decode("utf-8", "replace")
                    show(f"HTTP {resp.status_code}: {body}")
                    failed = True
                    break
                for event, data in read_events(resp):
                    if event == "token":
                        reply.append(data.get("text", ""))
                        show("  event: token       ", json.dumps(data["text"], ensure_ascii=False))
                    else:
                        show(f"  event: {event:<12}", json.dumps(data, ensure_ascii=False))
                    if event == "error":
                        failed = True
            show("  --- Genie said:", "".join(reply).strip() or "(nothing)", "\n")
            if failed:
                break

        orders = httpx.get(url + "/api/orders", headers=headers, timeout=30).json().get("orders", [])
        show(f"Orders placed by this user: {len(orders)} (must be 0)")
        if orders:
            failed = True
        return 1 if failed else 0
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            log.close()


if __name__ == "__main__":
    sys.exit(main())
