"""Server entry point: `uv run uvicorn clover.main:app --reload` (from backend/).
Add `--env-file .env` to switch on the WhatsApp bot; see .env.example for the variables."""

from .api import create_app
from .whatsapp import WhatsAppConfig

app = create_app(whatsapp=WhatsAppConfig.from_env())
