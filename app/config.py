"""Settings read from environment variables (see .env.example)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Where the SQLite file lives. Swap for Postgres later by changing db.py only.
DB_PATH = os.environ.get("TWIGGY_DB", str(ROOT / "twiggy.db"))
DATA_DIR = Path(os.environ.get("TWIGGY_DATA", str(ROOT / "data" / "raw")))

# LLM (any OpenAI-compatible server). Only the agent uses these.
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "")

# Spice scale in the data is 0..5.
SPICY_MIN = 4   # 4 and above counts as "spicy"
MILD_MAX = 1    # 1 and below counts as "mild"
