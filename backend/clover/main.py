"""Server entry point: `uv run uvicorn clover.main:app --reload` (from backend/), then open http://localhost:8000.
Add `--env-file .env` to switch on the WhatsApp bot (Meta and/or Twilio); see .env.example for the variables.
Live results are cached in CLOVER_CACHE_PATH (default: backend/.cache/clover.sqlite3)."""

import os
from pathlib import Path

from .api import create_app
from .cache import TTLCache
from .twilio_whatsapp import TwilioConfig
from .whatsapp import WhatsAppConfig

_DEFAULT_CACHE = Path(__file__).resolve().parent.parent / ".cache" / "clover.sqlite3"

app = create_app(
    whatsapp=WhatsAppConfig.from_env(),
    twilio=TwilioConfig.from_env(),
    cache=TTLCache(os.environ.get("CLOVER_CACHE_PATH") or _DEFAULT_CACHE),
)
