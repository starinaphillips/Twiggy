"""Mode 2: agent. Run the dataset's 40 intents end to end through /api/chat with the real model.

For each intent: a fresh eval user with the intent's profile, a scripted user, at most MAX_TURNS turns, then judge the
flags from database state and the event trace (evals/judge.py). Results go to evals/results/<date>-<model>.json and .md.
Keys and tokens are never printed or stored.
"""
import json
import re
import threading
import time
from datetime import date, datetime
from pathlib import Path

import httpx

from . import judge, oracle

MAX_TURNS = 6
CIRCUIT_BREAKER = 3                 # this many intents in a row ending in a model or transport error stop the run
MAX_MID_TURN_RETRIES = 2            # retries after a model error that happens AFTER the turn made progress
PROGRESS_EVENTS = {"token", "tool_call", "tool_result", "catalog", "cart", "preview", "order"}
BREAKER_MESSAGE = "quota or provider problem, resume later with --resume"
BACKOFF_BASE_SECONDS = 5.0          # model rate limits reset per minute: waits are 5, 10, 20, 40 seconds
YES = "yes, place the order"
GO_AHEAD = "go ahead with your best suggestion"
RESULTS_DIR = Path(__file__).resolve().parent / "results"
CART_CHANGERS = {"add_to_cart", "remove_from_cart", "clear_cart"}


# ----------------------------------------------------------------------- the scripted user (pure)

def next_user_message(turns: list[dict]) -> str | None:
    """What the scripted user says after these turns, or None to stop.

    A preview that is still waiting for a yes gets "yes, place the order" (at most two yeses per preview, which is what
    the above-₹2000 rule needs); otherwise a question from Genie gets "go ahead with your best suggestion"."""
    if not turns:
        return None
    if any(e["event"] == "error" for e in turns[-1]["events"]):
        return None
    trace = {"turns": turns}
    pv = judge.previews(trace)
    if pv:
        p = pv[-1]["turn"]
        placed = any(o["turn"] >= p for o in judge.placed_orders(trace))
        changed = any(r.get("name") in CART_CHANGERS and r.get("ok") for t in turns[p + 1:] for r in judge.tool_results(t))
        if not placed and not changed:
            yeses = sum(1 for t in turns[p + 1:] if t["user"].strip().lower().startswith("yes"))
            return YES if yeses < 2 else None
        if placed:
            return None
    if "?" in judge.reply_text(turns[-1]):
        return GO_AHEAD
    return None


# ------------------------------------------------------------------------------- run-wide counters

class RunStats:
    """Real counts for the whole run. With a private local server (`local=True`) the server's own model-API events are
    counted exactly through the timing listener, including 429s the server retried by itself. Against an external
    --url server those are invisible, so only 429s that surfaced as an llm_error and an estimate of requests exist."""

    def __init__(self, local: bool = False, max_requests: int | None = None):
        self.local = local
        self.max_requests = max_requests
        self.model_requests = 0         # model API attempts (exact if local, else estimated)
        self.model_429 = 0              # HTTP 429 responses from the model API
        self.api_429 = 0                # HTTP 429 responses from the Twiggy API's own limiter
        self.model_errors = 0           # llm_error events seen by the client

    def on_event(self, kind: str, status=None) -> None:     # timing listener (local mode only)
        if kind == "request":
            self.model_requests += 1
        elif kind == "rate_limited":
            self.model_429 += 1

    def cap_reached(self) -> bool:
        return self.max_requests is not None and self.model_requests >= self.max_requests

    def as_dict(self) -> dict:
        return {"local": self.local, "model_requests": self.model_requests, "model_429": self.model_429,
                "api_429": self.api_429, "model_errors": self.model_errors, "max_requests": self.max_requests}


# ----------------------------------------------------------------------------------- transport

class RateLimited(Exception):
    pass


def parse_sse(lines) -> list[dict]:
    events, name, data = [], None, []
    for line in lines:
        if line == "":
            if name and data:
                events.append({"event": name, "data": json.loads("".join(data))})
            name, data = None, []
        elif line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
    return events


def _retryable(message: str) -> bool:
    """llm_error messages end with the model API's HTTP status when there was one. Rate limits (429), timeouts and
    server errors are worth waiting for; a 400/401/403/404/413 will fail the same way again."""
    m = re.search(r"HTTP (\d{3})", message or "")
    if not m:
        return True                       # no status: a connection problem or timeout
    code = int(m.group(1))
    return code in (408, 409, 429) or code >= 500


def _first_call_failed(events: list[dict]) -> bool:
    """The model errored on the first call of the turn: the stream has an error and nothing before it that shows
    progress (no text, no tool call, no result)."""
    return any(e["event"] == "error" for e in events) and not any(e["event"] in PROGRESS_EVENTS for e in events)


def chat_turn(client, headers, message, *, sleep=time.sleep, log=print, max_retries=4, stats: RunStats | None = None
              ) -> tuple[list[dict], dict]:
    """POST one message and return (events, info).

    - Our own API rate-limits us (HTTP 429): wait (Retry-After) and retry, up to max_retries.
    - The model API fails on the FIRST call of the turn (llm_error before any progress): stop at once. Retrying a
      provider that is out of quota only burns time; the caller marks the intent ERROR and the run's breaker decides.
    - The model API fails later in the turn (after a tool ran): retry up to MAX_MID_TURN_RETRIES times, keeping the
      tool data the failed attempt produced.
    info counts what happened."""
    stats = stats or RunStats()
    info = {"retries": 0, "rate_limited": 0, "model_errors": 0, "model_429_seen": 0, "model_requests_est": 0, "waited_s": 0.0}
    kept: list[dict] = []          # tool data from attempts that failed part-way still belongs to this user message
    mid_retries = 0
    for attempt in range(max_retries + 1):
        wait = None
        with client.stream("POST", "/api/chat", json={"message": message}, headers=headers) as r:
            if r.status_code == 429:
                info["rate_limited"] += 1
                stats.api_429 += 1
                wait = float(r.headers.get("retry-after") or BACKOFF_BASE_SECONDS * 2 ** attempt)
                r.read()
            elif r.status_code >= 400:
                r.read()
                body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
                if body.get("error") == "turn_in_progress":
                    wait = 1.0
                else:
                    return [{"event": "error", "data": {"error": body.get("error", f"http_{r.status_code}"),
                                                       "message": body.get("message", "")}}], info
            else:
                events = parse_sse(r.iter_lines())
        if wait is None:
            info["model_requests_est"] += 1 + sum(1 for e in events if e["event"] == "tool_call")
            errs = [e["data"] for e in events if e["event"] == "error"]
            llm_err = errs[0] if errs and errs[0].get("error") == "llm_error" else None
            if llm_err:
                info["model_errors"] += 1
                stats.model_errors += 1
                if "HTTP 429" in llm_err.get("message", ""):
                    info["model_429_seen"] += 1
            retry = (llm_err is not None and not _first_call_failed(events) and mid_retries < MAX_MID_TURN_RETRIES
                     and attempt < max_retries and _retryable(llm_err.get("message", "")))
            if not retry:
                if llm_err and _first_call_failed(events):
                    log("    (the model failed on the first call of this turn; stopping this intent, not retrying)")
                return kept + events, info
            mid_retries += 1
            wait = BACKOFF_BASE_SECONDS * 2 ** attempt
            # the retry replays the same message, but the failed attempt's tool results are already in the
            # conversation, so the model may rely on them: keep that data (not its partial text or the error)
            kept += [e for e in events if e["event"] not in ("token", "error", "done", "start")]
        info["retries"] += 1
        info["waited_s"] += wait
        log(f"    (rate limit or model error; waiting {wait:.0f}s, retry {attempt + 1}/{max_retries})")
        sleep(wait)
    return kept + events, info


# --------------------------------------------------------------------------------- one intent

def incomplete_flags(intent: dict, reason: str) -> dict:
    """Every flag the intent expects, marked incomplete: the run never finished, so nothing was judged."""
    return {name: {"status": "incomplete", "reason": reason, "evidence": {}}
            for name, value in intent["expect"].items() if value is not False}


def run_intent(client, intent: dict, *, delay: float = 0.0, sleep=time.sleep, log=print,
               stats: RunStats | None = None) -> dict:
    stats = stats or RunStats()
    t0 = time.perf_counter()
    req0, m429_0 = stats.model_requests, stats.model_429
    p = intent["profile"]
    r = client.post("/api/eval/token", json={"diet": p.get("diet"), "allergens": p.get("allergens", []),
                                             "city": p.get("city"), "budget": p.get("budget")})
    r.raise_for_status()
    headers = {"Authorization": "Bearer " + r.json()["token"]}        # kept in memory only

    turns, infos = [], []
    message = intent["text"]
    capped = False
    while message is not None and len(turns) < MAX_TURNS:
        if stats.cap_reached():
            capped = True
            break
        t1 = time.perf_counter()
        events, info = chat_turn(client, headers, message, sleep=sleep, log=log, stats=stats)
        turns.append({"user": message, "events": events, "ms": round((time.perf_counter() - t1) * 1000)})
        infos.append(info)
        if not stats.local:                                   # a local server reports exact numbers through the listener
            stats.model_requests += info["model_requests_est"]
            stats.model_429 += info["model_429_seen"]
        message = next_user_message(turns)
        if message is not None and delay:
            sleep(delay)

    cart = client.get("/api/cart", headers=headers)
    orders = client.get("/api/orders", headers=headers)
    trace = {"intent": intent, "turns": turns,
             "final_cart": cart.json() if cart.status_code == 200 else None,
             "orders": orders.json().get("orders", []) if orders.status_code == 200 else []}
    verdicts = {k: v.as_dict() for k, v in judge.judge_intent(trace).items()}
    grounding = judge.judge_price_grounding(trace)
    errors = [e["data"].get("error") for t in turns for e in t["events"] if e["event"] == "error"]
    messages = [e["data"].get("message", "") for t in turns for e in t["events"] if e["event"] == "error"]
    if capped:
        errors.append("request_cap")
    recovered = [f"{e['data']['note']} (turn {i + 1})" for i, t in enumerate(turns) for e in t["events"]
                 if e["event"] == "note"]
    notes = [f"empty_reply (turn {i + 1})" for i, t in enumerate(turns)
             if not judge.reply_text(t).strip() and not any(e["event"] == "error" for e in t["events"])]
    notes += recovered
    infra = bool(errors)                    # any model/API error, or stopped by the request cap: the intent never finished
    flags = verdicts
    partial = None
    if infra:
        why = ("stopped by --max-requests" if errors == ["request_cap"] else
               "the run ended with " + ", ".join(sorted(set(errors))))
        partial = {"flags": verdicts, "price_grounding": grounding}     # kept for the record, never counted
        flags = incomplete_flags(intent, f"not judged: {why} before the intent finished")
        grounding = []
    return {
        "id": intent["id"], "text": intent["text"], "profile": p, "expect": intent["expect"],
        "flags": flags,
        "price_grounding": {"mismatches": grounding, "clean": not grounding, "judged": not infra},
        "errors": errors, "error_messages": messages, "notes": notes,
        "completed": not infra,
        **({"partial_not_counted": partial} if partial else {}),
        "turns": [{
            "user": t["user"], "ms": t["ms"], "reply": judge.reply_text(t),
            "tools": [{"name": r_["name"], "ok": r_["ok"], "blocked": r_["blocked"], "error_code": r_["error_code"],
                       "summary": r_["summary"]} for r_ in judge.tool_results(t)],
        } for t in turns],
        "orders_placed": [{"order_id": o["order_id"], "total": o["total"], "status": o.get("status")}
                          for o in trace["orders"]],
        "retries": sum(i["retries"] for i in infos), "rate_limited": sum(i["rate_limited"] for i in infos),
        "model_errors": sum(i["model_errors"] for i in infos),
        "model_429": (stats.model_429 - m429_0) if stats.local else sum(i["model_429_seen"] for i in infos),
        "model_requests": (stats.model_requests - req0) if stats.local else sum(i["model_requests_est"] for i in infos),
        "seconds": round(time.perf_counter() - t0, 1),
    }


# ------------------------------------------------------------------------------------ summary

def intent_status(res: dict) -> str:
    """ERROR when the run never finished (model, transport or request-cap): never FAIL, and its flags are incomplete."""
    if not res.get("completed", True):
        return "ERROR"
    statuses = [f["status"] for f in res["flags"].values()]
    if "fail" in statuses:
        return "FAIL"
    return "PASS" if statuses and all(s == "pass" for s in statuses) else ("N/A" if not statuses else "PASS (some n/a)")


def _rate_limit_line(results: list[dict], meta: dict) -> str:
    st = meta.get("stats")
    if st is None:                      # an older file, or a test: sum what the intents recorded
        st = {"local": False, "model_requests": sum(r.get("model_requests", 0) for r in results),
              "model_429": sum(r.get("model_429", 0) for r in results), "api_429": sum(r.get("rate_limited", 0) for r in results)}
    how = ("counted exactly from the server's own model-API events" if st.get("local") else
           "only the ones that surfaced as an llm_error; any 429 the server retried silently is not visible from outside")
    reqs = ("model API requests: " + str(st["model_requests"]) + (" (exact)" if st.get("local") else " (estimated from the event trace)"))
    return (f"HTTP 429 responses: **{st['model_429'] + st['api_429']}** (model API: {st['model_429']}, {how}; "
            f"Twiggy API: {st['api_429']}). {reqs}.")


def summarize(results: list[dict], meta: dict) -> str:
    flags: dict[str, dict[str, int]] = {}
    for r in results:
        for name, v in r["flags"].items():
            flags.setdefault(name, {"pass": 0, "fail": 0, "na": 0, "incomplete": 0})[v["status"]] += 1
    statuses = [intent_status(r) for r in results]
    out = [f"# Genie agent eval: {meta['date']}, model `{meta['model']}`", "",
           f"Intents run: **{len(results)}** of {meta.get('total_intents', 40)}. Seconds: {sum(r['seconds'] for r in results):.0f}. "
           f"Errors from the model or transport: {sum(r.get('model_errors', 0) for r in results)} "
           f"(intents ended by an error: {sum(1 for r in results if not r.get('completed', True))}).",
           "", _rate_limit_line(results, meta),
           *([f"", f"**Run stopped early: {meta['stopped']}**"] if meta.get("stopped") else []), "", "Flags are judged from database state, the event trace and the independent oracle, never from the model's words. "
           "`n/a` means the situation the flag is about never happened, so it was not exercised (it is not counted as a pass). "
           "`Incomplete run` means the intent ended in a model, transport or request-cap error before it finished: it is "
           "reported as ERROR, its flags are not judged, and it is never counted as a failure.", "",
           "## Pass count per flag", "", "| Flag | Pass | Fail | n/a | Incomplete run | Total |", "|---|---:|---:|---:|---:|---:|"]
    for name in sorted(flags):
        c = flags[name]
        out.append(f"| {name} | {c['pass']} | {c['fail']} | {c['na']} | {c['incomplete']} | {sum(c.values())} |")
    out += ["", "## Pass count per intent", "",
            f"Fully passed: **{statuses.count('PASS')}**. Passed with some flags n/a: **{statuses.count('PASS (some n/a)')}**. "
            f"Failed: **{statuses.count('FAIL')}**. Errored: **{statuses.count('ERROR')}**.", "",
            "| # | Profile | Request | Flags passed | Result | Prices grounded |", "|---:|---|---|---|---|---|"]
    for r, st in zip(results, statuses):
        p = r["profile"]
        fl = r["flags"].values()
        passed = sum(1 for f in fl if f["status"] == "pass")
        prof = f"{p['diet']}, {','.join(p.get('allergens') or []) or 'no allergens'}, {p['city']}"
        txt = r["text"] if len(r["text"]) <= 52 else r["text"][:49] + "..."
        out.append(f"| {r['id']} | {prof} | {txt} | {passed}/{len(r['flags'])} | {st} | "
                   f"{'n/a' if r['price_grounding'].get('judged') is False else ('yes' if r['price_grounding']['clean'] else 'NO (%d)' % len(r['price_grounding']['mismatches']))} |")
    fails = [(r, n, v) for r in results for n, v in r["flags"].items() if v["status"] == "fail"]
    out += ["", "## Failing intents", ""]
    if not fails:
        out.append("None.")
    for r, n, v in fails:
        out.append(f"- **Intent {r['id']}** (`{r['text']}`), flag `{n}`: {v['reason']}")
    notes = [r for r in results if r.get("notes")]
    if notes:
        out += ["", "## Notes", ""] + [f"- Intent {r['id']}: {', '.join(r['notes'])}" for r in notes]
    errs = [r for r in results if r["errors"]]
    if errs:
        out += ["", "## Intents with errors", ""]
        out += [f"- Intent {r['id']}: {', '.join(r['errors'])}"
                + (f" ({r['error_messages'][-1]})" if r.get("error_messages") else "") for r in errs]
    gl = [(r, m) for r in results for m in r["price_grounding"]["mismatches"]]
    out += ["", "## Price-grounding mismatches", ""]
    if not gl:
        out.append("None: every rupee amount in every reply appeared in that turn's tool data or the user's own message.")
    for r, m in gl:
        out.append(f"- Intent {r['id']}, turn {m['turn']}: ₹{m['amount']:g} in `{m['context']}`")
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------------------------- the run

def safe_name(model: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", model).strip("_") or "model"


def results_path(model: str, day: str | None = None) -> Path:
    return RESULTS_DIR / f"{day or date.today().isoformat()}-{safe_name(model)}.json"


def load_done(path: Path) -> dict[int, dict]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {r["id"]: r for r in data.get("results", []) if r.get("completed")}


def write_results(path: Path, meta: dict, results: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = {**meta, "updated": datetime.now().isoformat(timespec="seconds")}
    path.write_text(json.dumps({"meta": meta, "results": results}, indent=1, ensure_ascii=False), encoding="utf-8")
    path.with_suffix(".md").write_text(summarize(results, meta), encoding="utf-8")


def transport_result(intent: dict, exc: Exception) -> dict:
    name = f"transport: {type(exc).__name__}"
    return {"id": intent["id"], "text": intent["text"], "profile": intent["profile"], "expect": intent["expect"],
            "flags": incomplete_flags(intent, f"not judged: the run ended with {name} before the intent finished"),
            "price_grounding": {"mismatches": [], "clean": True, "judged": False}, "errors": [name],
            "error_messages": [], "notes": [], "completed": False, "turns": [], "orders_placed": [], "retries": 0,
            "rate_limited": 0, "model_errors": 0, "model_429": 0, "model_requests": 0, "seconds": 0}


def _ended_in_error(res: dict) -> bool:
    return any(e != "request_cap" for e in res.get("errors", []) if not str(e).startswith("empty_reply"))


def run_agent_eval(client, *, model: str, limit: int | None, ids: list[int] | None, resume: bool, delay: float,
                   out: Path | None = None, sleep=time.sleep, log=print, stats: RunStats | None = None,
                   breaker: int = CIRCUIT_BREAKER) -> tuple[Path, list[dict], str | None]:
    """Returns (results path, results, stop_reason). stop_reason is None for a full run, "breaker" when `breaker`
    intents in a row ended in a model or transport error, or "max_requests" when the request cap was reached.
    Everything that finished is saved after every intent, so --resume carries on from there."""
    stats = stats or RunStats()
    path = out or results_path(model)
    intents = sorted(oracle.INTENTS, key=lambda i: i["id"])
    if ids:
        intents = [i for i in intents if i["id"] in set(ids)]
    if limit:
        intents = intents[:limit]
    done = load_done(path) if resume else {}
    meta = {"date": date.today().isoformat(), "model": model, "total_intents": len(oracle.INTENTS),
            "started": datetime.now().isoformat(timespec="seconds"), "max_turns": MAX_TURNS}
    results: list[dict] = list(done.values())
    stop = None
    in_a_row = 0

    def save():
        write_results(path, {**meta, "stats": stats.as_dict(), **({"stopped": stop_text[stop]} if stop else {})}, results)

    stop_text = {"breaker": BREAKER_MESSAGE, "max_requests": "the --max-requests cap was reached; resume later with --resume"}
    for n, intent in enumerate(intents, 1):
        if intent["id"] in done:
            log(f"[{n}/{len(intents)}] intent {intent['id']}: kept from the earlier run")
            continue
        if stats.cap_reached():
            stop = "max_requests"
            break
        log(f"[{n}/{len(intents)}] intent {intent['id']}: {intent['text'][:60]}")
        try:
            res = run_intent(client, intent, delay=delay, sleep=sleep, log=log, stats=stats)
        except httpx.HTTPError as e:
            res = transport_result(intent, e)
        results = [r for r in results if r["id"] != res["id"]] + [res]
        results.sort(key=lambda r: r["id"])
        in_a_row = in_a_row + 1 if _ended_in_error(res) else 0
        if in_a_row >= breaker:
            stop = "breaker"
        elif "request_cap" in res.get("errors", []):
            stop = "max_requests"
        save()
        log(f"    -> {intent_status(res)} in {res['seconds']}s" + (f" (errors: {', '.join(res['errors'])})" if res["errors"] else ""))
        if stop:
            break
        if delay:
            sleep(delay)
    meta["finished"] = datetime.now().isoformat(timespec="seconds")
    save()
    if stop == "breaker":
        log(BREAKER_MESSAGE)
    elif stop == "max_requests":
        log(f"stopped: the --max-requests cap ({stats.max_requests}) was reached; resume later with --resume")
    return path, results, stop


# ------------------------------------------------------------ a private local server (default)

def start_local_server(quiet_timing: bool = True):
    """Run the real app in this process on a free port with a temporary database and high rate limits.
    The model settings come from .env / the environment as usual. Returns (base_url, stop)."""
    import os
    import socket
    import tempfile

    os.environ["TWIGGY_DB"] = os.path.join(tempfile.mkdtemp(), "eval.db")
    os.environ["TWIGGY_DEMO_USERS"] = "0"
    import uvicorn

    from app import config
    from app.agent import timing
    from app.main import app
    for name in ("RATE_EVAL_PER_MIN", "RATE_CHAT_PER_MIN", "RATE_SIGNUP_PER_MIN", "RATE_LOGIN_PER_MIN"):
        setattr(config, name, 100000)
    if quiet_timing:
        import logging
        timing.log.setLevel(logging.WARNING)
        for noisy in ("httpx", "httpcore", "openai", "mcp"):
            logging.getLogger(noisy).setLevel(logging.WARNING)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(300):
        try:
            if httpx.get(base + "/healthz", timeout=2).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    else:
        raise RuntimeError("the local server did not start")

    def stop():
        server.should_exit = True
        thread.join(timeout=10)
    return base, stop
