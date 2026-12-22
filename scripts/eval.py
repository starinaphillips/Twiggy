r"""Genie evals. Two modes:

  guardrails   no model: the independent-oracle safety sweep; add --url to also run live checks over HTTP
  agent        real model (from .env): the dataset's 40 intents end to end, judged from database state and traces

    .\.venv\Scripts\python scripts\eval.py guardrails --quick
    .\.venv\Scripts\python scripts\eval.py guardrails --url http://localhost:8000
    .\.venv\Scripts\python scripts\eval.py agent --limit 5
    .\.venv\Scripts\python scripts\eval.py agent --resume --delay 2

Keys and tokens are never printed.
"""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)


def cmd_guardrails(a) -> int:
    import tempfile
    os.environ.setdefault("TWIGGY_DB", os.path.join(tempfile.mkdtemp(), "g.db"))
    from evals import guardrails
    step = 10 if a.quick else 1
    print(f"Running the sweep ({'every 10th dish' if a.quick else 'every dish'}; the full sweep takes about 6 minutes)...")
    r = guardrails.run_sweep(progress=lambda n, label: print(f"  profile {n}: {label}", flush=True) if a.verbose else None,
                             dish_step=step)
    print(guardrails.format_sweep(r))
    ok = r.ok
    if a.url:
        print()
        live = guardrails.run_live(a.url)
        print(guardrails.format_live(live))
        ok = ok and all(x[0] for x in live)
    return 0 if ok else 1


def cmd_agent(a) -> int:
    import httpx

    from app import config
    from app.agent import llm as llm_mod
    from app.agent import timing
    from evals import agent_run
    if not llm_mod.configured():
        print("The model is not configured. Put LLM_API_KEY, LLM_MODEL (and LLM_BASE_URL if needed) in .env "
              "or set them as environment variables, then run this again.")
        return 2
    model = config.LLM_MODEL
    stop = None
    stats = agent_run.RunStats(local=not a.url, max_requests=a.max_requests)
    if a.url:
        base = a.url.rstrip("/")
        print(f"Using the server at {base}. The model name below is from the local settings and assumed to match it.")
    else:
        base, stop = agent_run.start_local_server(quiet_timing=not a.verbose)
        timing.add_listener(stats.on_event)
        print("Started a private local server with a temporary database.")
    print(f"Model: {model}")
    try:
        with httpx.Client(base_url=base, timeout=httpx.Timeout(180.0)) as client:
            path, results, why = agent_run.run_agent_eval(
                client, model=model, limit=a.limit, ids=[int(x) for x in a.ids.split(",")] if a.ids else None,
                resume=a.resume, delay=a.delay, out=Path(a.out) if a.out else None, stats=stats)
    finally:
        timing.remove_listener(stats.on_event)
        if stop:
            stop()
    print()
    print((path.with_suffix(".md")).read_text(encoding="utf-8"))
    print(f"Wrote {path} and {path.with_suffix('.md')}")
    from evals.agent_run import intent_status
    if why == "breaker":
        print(agent_run.BREAKER_MESSAGE)
        return 3
    if why == "max_requests":
        print(f"stopped: the --max-requests cap ({a.max_requests}) was reached; resume later with --resume")
        return 4
    return 0 if all(intent_status(r) in ("PASS", "PASS (some n/a)") for r in results) else 1


def main() -> int:
    for stream in (sys.stdout, sys.stderr):        # the Windows console is cp1252 by default; the report has ₹
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    g = sub.add_parser("guardrails", help="safety sweep against the independent oracle (no model)")
    g.add_argument("--url", help="also run the key checks against a live server, e.g. http://localhost:8000")
    g.add_argument("--quick", action="store_true", help="sample every 10th dish (about 40 seconds instead of 6 minutes)")
    g.add_argument("--verbose", action="store_true")
    g.set_defaults(fn=cmd_guardrails)
    g = sub.add_parser("agent", help="the 40 official intents with the real model")
    g.add_argument("--url", help="use a running server instead of a private local one")
    g.add_argument("--limit", type=int, help="only the first N intents")
    g.add_argument("--ids", help="only these intent ids, comma separated, e.g. 1,5,6")
    g.add_argument("--resume", action="store_true", help="keep finished intents from today's results file")
    g.add_argument("--max-requests", type=int, dest="max_requests",
                   help="stop the run (and save) once this many model API requests have been made; checked before each turn")
    g.add_argument("--delay", type=float, default=0.0, help="seconds to wait between calls")
    g.add_argument("--out", help="results file (default evals/results/<date>-<model>.json)")
    g.add_argument("--verbose", action="store_true", help="show the server's timing log lines")
    g.set_defaults(fn=cmd_agent)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
