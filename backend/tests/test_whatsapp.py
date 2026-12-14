import hashlib
import hmac
import json

import pytest
from factories import eyeliners, offline
from fastapi.testclient import TestClient

from clover.api import create_app
from clover.linkcheck import UNREACHABLE, LinkChecker
from clover.whatsapp import HELP_TEXT, NOT_TEXT, TRY_SEARCH, WhatsAppConfig, _short_name, whatsapp_router

CONFIG = WhatsAppConfig(
    verify_token="verify-me", app_secret="app-secret", access_token="token", phone_number_id="1234",
    web_url="https://clover.example",
)
SENDER = "919800000001"


def message_payload(*messages: dict) -> dict:
    """A webhook call shaped like Meta's (numbers and ids are made up)."""
    return {
        "object": "whatsapp_business_account",
        "entry": [{
            "id": "WABA_ID",
            "changes": [{
                "field": "messages",
                "value": {
                    "messaging_product": "whatsapp",
                    "metadata": {"display_phone_number": "15550000000", "phone_number_id": "1234"},
                    "contacts": [{"profile": {"name": "Test"}, "wa_id": SENDER}],
                    "messages": list(messages),
                },
            }],
        }],
    }


def text(body: str, id: str = "wamid.1") -> dict:
    return {"from": SENDER, "id": id, "timestamp": "1765280000", "type": "text", "text": {"body": body}}


STATUS_PAYLOAD = {
    "object": "whatsapp_business_account",
    "entry": [{"id": "WABA_ID", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp",
        "metadata": {"display_phone_number": "15550000000", "phone_number_id": "1234"},
        "statuses": [{"id": "wamid.out", "status": "delivered", "timestamp": "1765280001", "recipient_id": SENDER}],
    }}]}],
}


@pytest.fixture
def bot(catalog_of):
    """A test client plus the list of (recipient, text) replies the bot sent."""
    catalog = catalog_of(*eyeliners())
    links = LinkChecker(catalog, fetch=offline)
    app = create_app(catalog, links=links, serve_frontend=False)  # the bot router is added below
    sent: list[tuple[str, str]] = []
    app.include_router(whatsapp_router(catalog, CONFIG, send=lambda to, body: sent.append((to, body)), links=links))
    return TestClient(app), sent


def post(client: TestClient, payload: dict, secret: str = CONFIG.app_secret):
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/webhooks/whatsapp", content=body, headers={"X-Hub-Signature-256": signature,
                                                                     "Content-Type": "application/json"})


def test_verification_echoes_challenge(bot):
    client, _ = bot
    params = {"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "1158201444"}
    response = client.get("/webhooks/whatsapp", params=params)
    assert response.status_code == 200
    assert response.text == "1158201444"


def test_verification_rejects_wrong_token(bot):
    client, _ = bot
    params = {"hub.mode": "subscribe", "hub.verify_token": "guess", "hub.challenge": "1"}
    assert client.get("/webhooks/whatsapp", params=params).status_code == 403


def test_rejects_unsigned_or_forged_calls(bot):
    client, sent = bot
    assert post(client, message_payload(text("eyeliner")), secret="not-the-secret").status_code == 403
    assert client.post("/webhooks/whatsapp", json=message_payload(text("eyeliner"))).status_code == 403
    assert sent == []


def test_search_replies_with_top_picks(bot):
    client, sent = bot
    assert post(client, message_payload(text("organic eyeliner"))).status_code == 200
    [(to, reply)] = sent
    assert to == SENDER
    assert reply.startswith('Top picks for "organic eyeliner":')
    assert "1. *Herbal Eyeliner* ⭐ Best pick" in reply
    assert "₹549 at Nykaa · Eco" in reply
    assert "❌" in reply  # the "100% chemical-free" liner is called out
    assert "Compare all: https://clover.example/?q=organic+eyeliner" in reply


def test_link_reply_checks_the_product(bot):
    client, sent = bot
    post(client, message_payload(text("is this good? https://www.flipkart.com/purenova-liner/p/itmabc123?pid=X")))
    [(_, reply)] = sent
    assert reply.startswith("*100% Chemical-Free Liner*")
    assert "Claim can't be true" in reply
    assert "Better picks:" in reply and "*Herbal Eyeliner*" in reply
    assert reply.endswith("Details: https://clover.example/?product=chemical-free")


def test_unknown_link_says_so(bot):
    client, sent = bot
    post(client, message_payload(text("https://www.nykaa.com/something-else/p/999")))
    assert sent == [(SENDER, f"{UNREACHABLE}\n\n{TRY_SEARCH}")]


@pytest.mark.parametrize("body", ["help", "Hi!", "  "])
def test_help(bot, body):
    client, sent = bot
    post(client, message_payload(text(body)))
    assert sent == [(SENDER, HELP_TEXT)]


def test_non_text_message_gets_a_hint(bot):
    client, sent = bot
    image = {"from": SENDER, "id": "wamid.img", "timestamp": "1765280000", "type": "image", "image": {"id": "media"}}
    post(client, message_payload(image))
    assert sent == [(SENDER, NOT_TEXT)]


def test_receipts_and_repeats_send_nothing_new(bot):
    client, sent = bot
    assert post(client, STATUS_PAYLOAD).status_code == 200
    post(client, message_payload(text("eyeliner", id="wamid.same")))
    post(client, message_payload(text("eyeliner", id="wamid.same")))
    assert len(sent) == 1


def test_config_from_env(monkeypatch):
    for var in ("WHATSAPP_VERIFY_TOKEN", "WHATSAPP_APP_SECRET", "WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID"):
        monkeypatch.delenv(var, raising=False)
    assert WhatsAppConfig.from_env() is None
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "v")
    with pytest.raises(RuntimeError, match="WHATSAPP_APP_SECRET"):
        WhatsAppConfig.from_env()


def test_long_store_titles_are_shortened_for_chat():
    assert _short_name("MILTON Aqua 500 Stainless Steel Water Bottle 485 ml | Leak-Proof | Rust Proof") == (
        "MILTON Aqua 500 Stainless Steel Water Bottle 485 ml"
    )
    assert _short_name("Plum, Hello Aloe") == "Plum, Hello Aloe"  # a short first part isn't enough on its own
    assert len(_short_name("word " * 40)) <= 71
