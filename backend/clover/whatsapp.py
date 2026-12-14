"""WhatsApp bot on Meta's WhatsApp Cloud API: the webhook, the reply text, and sending replies."""

import hashlib
import hmac
import json
import logging
import os
import re
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from .catalog import Catalog
from .linkcheck import LinkChecker
from .live.websearch import LiveSearcher
from .models import Finding, ProductResult, Weights
from .rank import FLAGGED_VERDICTS
from .search import run_search

log = logging.getLogger(__name__)

Sender = Callable[[str, str], None]  # (recipient's WhatsApp id, message text)

HELP_TEXT = (
    "Hi! I'm Clover 🍀 I compare prices across Indian stores and check eco claims against real certifications.\n\n"
    "• Send what you're shopping for, e.g. *organic shampoo* or *5 star ac*\n"
    "• Or paste a product link from Amazon, Flipkart, Nykaa or an eco brand store to check its claims"
)
NOT_TEXT = "I can only read text for now. Send what you're shopping for, or paste a product link."
TRY_SEARCH = "Meanwhile, send what you're shopping for, e.g. *organic shampoo*."
_HELP_WORDS = {"", "help", "hi", "hello", "hey", "start", "menu"}
_URL = re.compile(r"https?://\S+")
_MARK = {"positive": "✅", "warning": "⚠️", "violation": "❌", "info": "ℹ️"}


@dataclass(frozen=True)
class WhatsAppConfig:
    verify_token: str  # any secret string; Meta sends it back when we register the webhook
    app_secret: str  # Meta app secret; signs every webhook call
    access_token: str
    phone_number_id: str
    api_version: str = "v26.0"
    web_url: str | None = None  # web app address; replies link there for full results

    @classmethod
    def from_env(cls) -> "WhatsAppConfig | None":
        """Read WHATSAPP_* variables. None when none are set (bot off); an error when only some are."""
        names = {
            "verify_token": "WHATSAPP_VERIFY_TOKEN",
            "app_secret": "WHATSAPP_APP_SECRET",
            "access_token": "WHATSAPP_ACCESS_TOKEN",
            "phone_number_id": "WHATSAPP_PHONE_NUMBER_ID",
        }
        values = {field: os.environ.get(var, "").strip() for field, var in names.items()}
        if not any(values.values()):
            return None
        missing = [names[field] for field, value in values.items() if not value]
        if missing:
            raise RuntimeError(f"WhatsApp bot is only partly configured. Also set: {', '.join(missing)}")
        return cls(
            **values,
            api_version=os.environ.get("WHATSAPP_API_VERSION", "").strip() or cls.api_version,
            web_url=os.environ.get("CLOVER_WEB_URL", "").strip() or None,
        )


# --- Reply text -------------------------------------------------------------


def reply_for(
    text: str, links: LinkChecker, web_url: str | None = None, *, live: LiveSearcher | None = None
) -> str:
    """The bot's answer to one text message: help, a link check, or the top 3 picks for a search."""
    if text.strip().lower().strip("!?. ") in _HELP_WORDS:
        return HELP_TEXT
    link = _URL.search(text)
    if link:
        return _link_reply(link.group(), links, web_url)
    return _search_reply(text.strip(), links.catalog, web_url, live=live)


def _search_reply(q: str, catalog: Catalog, web_url: str | None, *, live: LiveSearcher | None = None) -> str:
    found = run_search(catalog, q[:200], None, Weights(), limit=3, live=live)
    if not found.results:
        return found.message or HELP_TEXT
    lines = [f'Top picks for "{q}":']
    for i, r in enumerate(found.results, 1):
        lines += ["", f"{i}. {_headline(r)}"]
        reason = _reason(r)
        if reason:
            lines.append(f"{_MARK[reason.kind]} {reason.title}")
    if web_url:
        lines += ["", f"Compare all: {_web_link(web_url, q=q)}"]
    return "\n".join(lines)


def _link_reply(url: str, links: LinkChecker, web_url: str | None) -> str:
    checked = links.check(url, Weights())
    if checked.product is None:
        return f"{checked.message}\n\n{TRY_SEARCH}"
    result, alternatives = checked.product, checked.alternatives
    lines = [_headline(result)]
    if checked.source == "live":
        lines.append("_Read from the store page just now. Certifications not checked yet._")
    lines.append("")
    lines += [f"{_MARK[f.kind]} {f.title}" for f in result.eco.findings[:4]]
    better = [a for a in alternatives if a.scores.overall > result.scores.overall][:2]
    if better:
        lines += ["", "Better picks:"] + [f"• {_headline(a)}" for a in better]
    else:
        lines += ["", "This is the top pick among similar products we track."]
    if web_url:
        details = _web_link(web_url, url=url) if checked.source == "live" else _web_link(web_url, product=result.id)
        lines += ["", f"Details: {details}"]
    return "\n".join(lines)


def _headline(r: ProductResult) -> str:
    """Name, then best price and Eco Score on the next line."""
    o = r.best_offer
    pick = " ⭐ Best pick" if "best_pick" in r.badges else ""
    stock = "" if o.in_stock else " (out of stock)"
    return (
        f"*{_short_name(r.name)}*{pick}\n"
        f"₹{o.price:,.0f} at {o.store_name}{stock} · Eco {r.eco.score}/100, {r.eco.verdict_label}"
    )


def _short_name(name: str, limit: int = 70) -> str:
    """Store titles run long ("MILTON Aqua 500 ... | Leak-Proof | Rust Proof | ..."): keep the part before the
    first "|" or "," once it says enough, and cut at a word near the limit."""
    head = re.split(r"\s*[|,]\s*", name, maxsplit=1)[0]
    if len(head) >= 25:
        name = head
    if len(name) <= limit:
        return name
    return name[:limit].rsplit(" ", 1)[0].rstrip(" -–(") + "…"


def _reason(r: ProductResult) -> Finding | None:
    """One line on why: the first problem for a flagged product, else the first thing that checked out."""
    kinds = ("violation", "warning") if r.eco.verdict in FLAGGED_VERDICTS else ("positive",)
    return next((f for f in r.eco.findings if f.kind in kinds), None)


def _web_link(web_url: str, **params: str) -> str:
    return f"{web_url.rstrip('/')}/?{urlencode(params)}"


# --- Webhook ----------------------------------------------------------------


def incoming_messages(payload: dict) -> list[tuple[str, str, str | None]]:
    """(message id, sender, text) for each message in a webhook call; text is None for images, voice notes etc.
    Delivery and read receipts carry no messages and are skipped."""
    out = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for m in change.get("value", {}).get("messages", []):
                text = m.get("text", {}).get("body") if m.get("type") == "text" else None
                out.append((m["id"], m["from"], text))
    return out


def graph_sender(config: WhatsAppConfig) -> Sender:
    """Sends a text message through the WhatsApp Cloud API."""
    endpoint = f"https://graph.facebook.com/{config.api_version}/{config.phone_number_id}/messages"

    def send(to: str, body: str) -> None:
        data = {"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": body, "preview_url": False}}
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(data).encode(),
            headers={"Authorization": f"Bearer {config.access_token}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                response.read()
        except urllib.error.HTTPError as e:  # e.g. an expired token, or a number not on the test list
            log.warning("WhatsApp send failed (%s): %s", e.code, e.read()[:500].decode(errors="replace"))
        except urllib.error.URLError as e:
            log.warning("WhatsApp send failed: %s", e.reason)

    return send


def whatsapp_router(
    catalog: Catalog,
    config: WhatsAppConfig,
    send: Sender | None = None,
    links: LinkChecker | None = None,
    live: LiveSearcher | None = None,
) -> APIRouter:
    send = send or graph_sender(config)
    links = links or LinkChecker(catalog)
    router = APIRouter()
    seen: deque[str] = deque(maxlen=1000)  # Meta may deliver the same message more than once

    def answer(to: str, text: str | None) -> None:
        send(to, NOT_TEXT if text is None else reply_for(text, links, config.web_url, live=live))

    @router.get("/webhooks/whatsapp", response_class=PlainTextResponse, include_in_schema=False)
    def verify(
        mode: str = Query("", alias="hub.mode"),
        token: str = Query("", alias="hub.verify_token"),
        challenge: str = Query("", alias="hub.challenge"),
    ) -> str:
        """Meta calls this once when the webhook URL is registered."""
        if mode != "subscribe" or not hmac.compare_digest(token.encode(), config.verify_token.encode()):
            raise HTTPException(403, "Verification failed")
        return challenge

    @router.post("/webhooks/whatsapp", include_in_schema=False)
    async def receive(request: Request, background: BackgroundTasks) -> dict:
        body = await request.body()
        expected = "sha256=" + hmac.new(config.app_secret.encode(), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(request.headers.get("x-hub-signature-256", "").encode(), expected.encode()):
            raise HTTPException(403, "Bad signature")
        for message_id, sender, text in incoming_messages(json.loads(body)):
            if message_id in seen:
                continue
            seen.append(message_id)
            background.add_task(answer, sender, text)  # reply after Meta gets its 200; it retries slow webhooks
        return {"status": "ok"}

    return router
