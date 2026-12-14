"""The WhatsApp bot through Twilio's WhatsApp Sandbox: no Meta business verification needed.

Each phone joins once by sending the sandbox's join code ("join <two words>") to the sandbox number. Replies are
the same as the Meta bot's (whatsapp.reply_for). They go back in the webhook's own answer (TwiML), because Twilio's
free trial refuses free-form messages sent through its Messages API.
"""

import asyncio
import base64
import hashlib
import hmac
import os
import re
from collections import deque
from dataclasses import dataclass
from urllib.parse import parse_qsl
from xml.sax.saxutils import escape

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from .catalog import Catalog
from .linkcheck import LinkChecker
from .live.websearch import LiveSearcher
from .whatsapp import NOT_TEXT, reply_for

EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'
MAX_BODY = 1600  # Twilio's limit for one WhatsApp message
REPLY_WITHIN = 12.0  # seconds; Twilio gives up on a webhook after 15
STILL_SEARCHING = (
    "Still searching the stores for that. Send the same message again in a few seconds and the results will be ready."
)


@dataclass(frozen=True)
class TwilioConfig:
    account_sid: str
    auth_token: str  # signs every webhook call, and authenticates replies
    whatsapp_from: str  # the sandbox number, e.g. "whatsapp:+14155238886"
    web_url: str | None = None

    @classmethod
    def from_env(cls) -> "TwilioConfig | None":
        """Read TWILIO_* variables. None when none are set (bot off); an error when only some are."""
        names = {
            "account_sid": "TWILIO_ACCOUNT_SID",
            "auth_token": "TWILIO_AUTH_TOKEN",
            "whatsapp_from": "TWILIO_WHATSAPP_FROM",
        }
        values = {field: os.environ.get(var, "").strip() for field, var in names.items()}
        if not any(values.values()):
            return None
        missing = [names[field] for field, value in values.items() if not value]
        if missing:
            raise RuntimeError(f"Twilio WhatsApp bot is only partly configured. Also set: {', '.join(missing)}")
        number = re.sub(r"[\s()-]", "", values["whatsapp_from"].removeprefix("whatsapp:"))  # "+1 415-523 8886"
        values["whatsapp_from"] = "whatsapp:" + number
        return cls(**values, web_url=os.environ.get("CLOVER_WEB_URL", "").strip() or None)


def signature(auth_token: str, url: str, params: dict[str, str]) -> str:
    """Twilio's X-Twilio-Signature: HMAC-SHA1 of the URL followed by each parameter name and value, sorted by name."""
    data = url + "".join(k + params[k] for k in sorted(params))
    return base64.b64encode(hmac.new(auth_token.encode(), data.encode(), hashlib.sha1).digest()).decode()


def _public_urls(request: Request) -> list[str]:
    """The URL Twilio signed. Behind a proxy (Render, Cloud Run) the app may see http:// for an https:// address."""
    url = str(request.url)
    return list(dict.fromkeys([url, url.replace("http://", "https://", 1)]))


def twiml(body: str) -> str:
    """A webhook answer that sends `body` back to the person who wrote."""
    if len(body) > MAX_BODY:
        body = body[: MAX_BODY - 1] + "…"
    return f'<?xml version="1.0" encoding="UTF-8"?><Response><Message>{escape(body)}</Message></Response>'


def twilio_router(
    catalog: Catalog,
    config: TwilioConfig,
    links: LinkChecker | None = None,
    live: LiveSearcher | None = None,
    reply_within: float = REPLY_WITHIN,
) -> APIRouter:
    links = links or LinkChecker(catalog)
    router = APIRouter()
    seen: deque[str] = deque(maxlen=1000)  # Twilio retries a webhook that fails or times out

    @router.post("/webhooks/twilio", include_in_schema=False)
    async def receive(request: Request) -> Response:
        params = dict(parse_qsl((await request.body()).decode(), keep_blank_values=True))
        given = request.headers.get("x-twilio-signature", "")
        if not any(
            hmac.compare_digest(given.encode(), signature(config.auth_token, url, params).encode())
            for url in _public_urls(request)
        ):
            raise HTTPException(403, "Bad signature")
        sid, sender = params.get("MessageSid", ""), params.get("From", "")
        if not sid or not sender or sid in seen:
            return Response(EMPTY_TWIML, media_type="application/xml")
        seen.append(sid)
        has_media = params.get("NumMedia", "0") not in ("", "0")
        text = None if has_media and not params.get("Body") else params.get("Body", "")
        if text is None:
            return Response(twiml(NOT_TEXT), media_type="application/xml")
        work = asyncio.ensure_future(run_in_threadpool(reply_for, text, links, config.web_url, live=live))
        try:
            body = await asyncio.wait_for(asyncio.shield(work), reply_within)
        except TimeoutError:
            # The search keeps running and fills the cache, so sending the message again answers at once.
            body = STILL_SEARCHING
        return Response(twiml(body), media_type="application/xml")

    return router
