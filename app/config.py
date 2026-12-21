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

# Spice scale in the data is 0..5.
SPICY_MIN = 4   # 4 and above counts as "spicy"
MILD_MAX = 1    # 1 and below counts as "mild"
