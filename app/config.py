"""Settings read from environment variables (see .env.example).

If a `.env` file exists next to the `app` folder (or at the path in TWIGGY_ENV_FILE) it is read first, so a local run
needs no `$env:` lines. Real environment variables always win over the file, and no value is ever logged."""
import logging
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def parse_env_text(text: str) -> dict[str, str]:
    """KEY=value lines. Supports `export KEY=...`, # comments, and 'single' or "double" quotes."""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, sep, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not key or not key.replace("_", "").isalnum():
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        out[key] = value
    return out


def load_env_file(path=None) -> int:
    """Copy settings from the .env file into os.environ WITHOUT replacing variables that are already set.
    Returns how many were added. Logs only that count, never a name or a value."""
    path = Path(path or os.environ.get("TWIGGY_ENV_FILE") or ROOT / ".env")
    try:
        text = path.read_text(encoding="utf-8-sig")       # -sig: PowerShell's Out-File writes a BOM
    except OSError:
        return 0
    added = 0
    for key, value in parse_env_text(text).items():
        if key not in os.environ:
            os.environ[key] = value
            added += 1
    if added:
        logging.getLogger("uvicorn.error").info("Loaded %d setting(s) from the .env file", added)
    return added


load_env_file()

# Where the SQLite file lives. Swap for Postgres later by changing db.py only.
DB_PATH = os.environ.get("TWIGGY_DB", str(ROOT / "twiggy.db"))
DATA_DIR = Path(os.environ.get("TWIGGY_DATA", str(ROOT / "data" / "raw")))

# LLM (any OpenAI-compatible server). Only the agent uses these.
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "")


def parse_reasoning_effort(raw: str | None) -> str:
    """LLM_REASONING_EFFORT: low, medium or high, or empty (then the parameter is not sent at all). Anything else is
    ignored with a warning rather than stopping the app."""
    value = (raw or "").strip().lower()
    if value in ("low", "medium", "high"):
        return value
    if value:
        logging.getLogger("uvicorn.error").warning("LLM_REASONING_EFFORT must be low, medium or high; ignoring it.")
    return ""


LLM_REASONING_EFFORT = parse_reasoning_effort(os.environ.get("LLM_REASONING_EFFORT"))

# Delivery model. No fees, no taxes: an order total is exactly sum(price x quantity).
AVG_SPEED_KMPH = 25.0        # average courier speed
ROAD_FACTOR = 1.3            # roads are longer than the straight line
MAX_DELIVERY_KM = 30.0       # refuse only when the user gave exact lat/lng and the restaurant is farther

# Order flow
HIGH_VALUE_LIMIT = 2000      # rupees; strictly above this, place_order needs high_value_ack=true
CONFIRMATION_TTL_MINUTES = 10
MAX_QTY_PER_DISH = 50

# Order lifecycle, in minutes since the order was placed (no background worker; status is computed).
#   PLACED -> ACCEPTED at 1 -> PREPARING at 3 -> OUT_FOR_DELIVERY at prep_minutes -> DELIVERED at eta_minutes
ACCEPT_AFTER_MIN = 1
PREPARE_AFTER_MIN = 3


def _parse_speed(raw) -> float:
    """SIM_SPEED=60 makes the order lifecycle run 60x faster (for demos). Must be a number above 0."""
    try:
        speed = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"SIM_SPEED must be a number, got {raw!r}")
    if not speed > 0 or speed == float("inf"):
        raise ValueError(f"SIM_SPEED must be above 0, got {raw!r}")
    return speed


# Scales ONLY the order lifecycle clock (PLACED -> DELIVERED). Never the confirmation expiry.
SIM_SPEED = _parse_speed(os.environ.get("SIM_SPEED", "1"))

# Auth
TOKEN_TTL_DAYS = 30
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 256

# Rate limits: requests per minute per client address. Read at call time, so tests can change them.
RATE_SIGNUP_PER_MIN = int(os.environ.get("RATE_SIGNUP_PER_MIN", "10"))
RATE_LOGIN_PER_MIN = int(os.environ.get("RATE_LOGIN_PER_MIN", "20"))
RATE_EVAL_PER_MIN = int(os.environ.get("RATE_EVAL_PER_MIN", "600"))   # test harnesses mint many users
# The /mcp endpoint has no rate limit on purpose (agents call tools in bursts).

# Genie agent
AGENT_MAX_LLM_STEPS = 8          # model calls per user message; stops a model that loops
AGENT_MAX_TOOL_CALLS = 14        # tool calls per user message
AGENT_MAX_MESSAGE_CHARS = 2000
AGENT_HISTORY_MESSAGES = 60      # older turns are dropped (whole turns at a time)
LLM_TEMPERATURE = float(os.environ.get("LLM_TEMPERATURE", "0.2"))
LLM_TIMEOUT_SECONDS = float(os.environ.get("LLM_TIMEOUT_SECONDS", "60"))
RATE_CHAT_PER_MIN = int(os.environ.get("RATE_CHAT_PER_MIN", "30"))

# Spice scale in the data is 0..5.
SPICY_MIN = 4   # 4 and above counts as "spicy"
MILD_MAX = 1    # 1 and below counts as "mild"
