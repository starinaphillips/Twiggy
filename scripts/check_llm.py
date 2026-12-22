r"""One tiny call to the chat model, to see whether the key, model name and URL work.

    .\.venv\Scripts\python scripts\check_llm.py

Reads LLM_BASE_URL / LLM_API_KEY / LLM_MODEL (and LLM_REASONING_EFFORT if set) from .env or the environment.
Prints only: OK or FAIL, the HTTP status, and the latency. It never prints the key, the URL, the model name or any
text the server sent back. Exit code 0 = OK, 1 = FAIL."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from app import config  # noqa: E402  (loading it reads .env; real environment variables win)

REASONS = {400: "bad request (check the model name and parameters)", 401: "authentication failed (check the key)",
           403: "forbidden (check the key's permissions)", 404: "not found (check the model name and base URL)",
           408: "timeout at the provider", 413: "request too large", 429: "rate limited or out of quota"}


def main() -> int:
    if not (config.LLM_API_KEY and config.LLM_MODEL):
        print("FAIL  HTTP none  0 ms  (LLM_API_KEY and LLM_MODEL must both be set)")
        return 1
    url = (config.LLM_BASE_URL or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
    body = {"model": config.LLM_MODEL, "messages": [{"role": "user", "content": "Reply with the word OK."}],
            "max_tokens": 16, "temperature": 0}
    if config.LLM_REASONING_EFFORT:
        body["reasoning_effort"] = config.LLM_REASONING_EFFORT
    t0 = time.perf_counter()
    try:
        r = httpx.post(url, json=body, headers={"Authorization": "Bearer " + config.LLM_API_KEY}, timeout=60)
    except httpx.TimeoutException:
        print(f"FAIL  HTTP none  {round((time.perf_counter() - t0) * 1000)} ms  (timed out)")
        return 1
    except httpx.HTTPError as e:
        print(f"FAIL  HTTP none  {round((time.perf_counter() - t0) * 1000)} ms  ({type(e).__name__}: check the base URL and your network)")
        return 1
    ms = round((time.perf_counter() - t0) * 1000)
    if r.status_code == 200:
        print(f"OK  HTTP 200  {ms} ms")
        return 0
    why = REASONS.get(r.status_code) or ("provider error" if r.status_code >= 500 else "request refused")
    print(f"FAIL  HTTP {r.status_code}  {ms} ms  ({why})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
