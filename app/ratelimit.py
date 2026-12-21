"""A small in-memory rate limiter (sliding window, per client address and per bucket).

Good enough for one server process. With several processes, each keeps its own count;
the upgrade path is a shared store such as Redis.
"""
import threading
import time
from collections import defaultdict, deque

from .errors import TwiggyError

_lock = threading.Lock()
_hits: dict[tuple[str, str], deque] = defaultdict(deque)
WINDOW_SECONDS = 60


def check(bucket: str, client: str, limit: int) -> None:
    """Count one request; raise rate_limited if this client already used its `limit` in the last minute."""
    now = time.monotonic()
    with _lock:
        q = _hits[(bucket, client)]
        while q and now - q[0] >= WINDOW_SECONDS:
            q.popleft()
        if len(q) >= limit:
            retry = max(1, int(WINDOW_SECONDS - (now - q[0])) + 1)
            err = TwiggyError("rate_limited", f"Too many requests. Try again in {retry} seconds.")
            err.retry_after = retry
            raise err
        q.append(now)
        if len(_hits) > 10_000:                      # keep memory bounded
            for key in [k for k, v in _hits.items() if not v or now - v[-1] >= WINDOW_SECONDS]:
                del _hits[key]


def reset() -> None:
    with _lock:
        _hits.clear()
