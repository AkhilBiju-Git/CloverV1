"""The WhatsApp bot through Twilio's WhatsApp Sandbox: no Meta business verification needed.

Each phone joins once by sending the sandbox's join code ("join <two words>") to the sandbox number. Replies are
the same as the Meta bot's (whatsapp.reply_for); only the webhook format and the sending API differ.
"""

import base64
import hashlib
import hmac
import logging
import os
import re
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import Response

from .catalog import Catalog
from .linkcheck import LinkChecker
from .live.websearch import LiveSearcher
from .whatsapp import NOT_TEXT, Sender, reply_for

log = logging.getLogger(__name__)

EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'
MAX_BODY = 1600  # Twilio's limit for one WhatsApp message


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


def twilio_sender(config: TwilioConfig) -> Sender:
    """Sends a WhatsApp message through Twilio's Messages API."""
    endpoint = f"https://api.twilio.com/2010-04-01/Accounts/{config.account_sid}/Messages.json"
    auth = base64.b64encode(f"{config.account_sid}:{config.auth_token}".encode()).decode()

    def send(to: str, body: str) -> None:
        if len(body) > MAX_BODY:
            body = body[: MAX_BODY - 1] + "…"
        data = urlencode({"From": config.whatsapp_from, "To": to, "Body": body}).encode()
        request = urllib.request.Request(endpoint, data=data, headers={"Authorization": f"Basic {auth}"})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                response.read()
        except urllib.error.HTTPError as e:  # e.g. a phone that hasn't joined the sandbox, or trial credit used up
            log.warning("Twilio send failed (%s): %s", e.code, e.read()[:500].decode(errors="replace"))
        except urllib.error.URLError as e:
            log.warning("Twilio send failed: %s", e.reason)

    return send


def twilio_router(
    catalog: Catalog,
    config: TwilioConfig,
    send: Sender | None = None,
    links: LinkChecker | None = None,
    live: LiveSearcher | None = None,
) -> APIRouter:
    send = send or twilio_sender(config)
    links = links or LinkChecker(catalog)
    router = APIRouter()
    seen: deque[str] = deque(maxlen=1000)  # Twilio retries a webhook that fails or times out

    def answer(to: str, text: str | None) -> None:
        send(to, NOT_TEXT if text is None else reply_for(text, links, config.web_url, live=live))

    @router.post("/webhooks/twilio", include_in_schema=False)
    async def receive(request: Request, background: BackgroundTasks) -> Response:
        params = dict(parse_qsl((await request.body()).decode(), keep_blank_values=True))
        given = request.headers.get("x-twilio-signature", "")
        if not any(
            hmac.compare_digest(given.encode(), signature(config.auth_token, url, params).encode())
            for url in _public_urls(request)
        ):
            raise HTTPException(403, "Bad signature")
        sid, sender = params.get("MessageSid", ""), params.get("From", "")
        if sid and sender and sid not in seen:
            seen.append(sid)
            has_media = params.get("NumMedia", "0") not in ("", "0")
            text = None if has_media and not params.get("Body") else params.get("Body", "")
            # Reply after Twilio gets its answer: a live search can take longer than Twilio's 15 s webhook timeout.
            background.add_task(answer, sender, text)
        return Response(EMPTY_TWIML, media_type="application/xml")

    return router
