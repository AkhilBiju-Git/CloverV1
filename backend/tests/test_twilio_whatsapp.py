import html
import re
import time
from urllib.parse import urlencode

from factories import eyeliners
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clover.linkcheck import LinkChecker
from clover.twilio_whatsapp import STILL_SEARCHING, TwilioConfig, signature, twilio_router
from clover.whatsapp import HELP_TEXT, NOT_TEXT

CONFIG = TwilioConfig(account_sid="AC123", auth_token="secret", whatsapp_from="whatsapp:+14155238886")
URL = "http://testserver/webhooks/twilio"
SENDER = "whatsapp:+919800000001"


def client(catalog_of, **kwargs):
    catalog = catalog_of(*eyeliners())
    app = FastAPI()
    app.include_router(twilio_router(catalog, CONFIG, links=LinkChecker(catalog), **kwargs))
    return TestClient(app)


def reply(r) -> str | None:
    """The message text in a webhook answer, or None when it sends nothing."""
    found = re.search(r"<Message>(.*)</Message>", r.text, re.S)
    return html.unescape(found.group(1)) if found else None


def post(c, params: dict, token: str = "secret", url: str = URL):
    return c.post(
        "/webhooks/twilio",
        content=urlencode(params),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Twilio-Signature": signature(token, url, params),
        },
    )


def message(body: str, sid: str = "SM1", **extra) -> dict:
    return {"MessageSid": sid, "From": SENDER, "To": CONFIG.whatsapp_from, "Body": body, "NumMedia": "0", **extra}


def test_signed_message_gets_a_reply(catalog_of):
    r = post(client(catalog_of), message("hi"))
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/xml")
    assert reply(r) == HELP_TEXT


def test_search_reply(catalog_of):
    assert reply(post(client(catalog_of), message("eyeliner"))).startswith('Top picks for "eyeliner"')


def test_bad_signature_is_rejected(catalog_of):
    r = post(client(catalog_of), message("hi"), token="wrong")
    assert r.status_code == 403


def test_https_address_behind_a_proxy_is_accepted(catalog_of):
    r = post(client(catalog_of), message("hi"), url=URL.replace("http://", "https://"))
    assert r.status_code == 200 and reply(r) == HELP_TEXT


def test_repeat_delivery_is_answered_once(catalog_of):
    c = client(catalog_of)
    assert reply(post(c, message("hi"))) and reply(post(c, message("hi"))) is None


def test_media_only_message(catalog_of):
    assert reply(post(client(catalog_of), message("", NumMedia="1"))) == NOT_TEXT


def test_slow_search_asks_to_send_again(catalog_of, monkeypatch):
    monkeypatch.setattr("clover.twilio_whatsapp.reply_for", lambda *a, **k: time.sleep(0.5) or "late")
    assert reply(post(client(catalog_of, reply_within=0.05), message("eyeliner"))) == STILL_SEARCHING


def test_reply_text_is_escaped_for_xml(catalog_of, monkeypatch):
    monkeypatch.setattr("clover.twilio_whatsapp.reply_for", lambda *a, **k: "Tom & Jerry <3")
    assert reply(post(client(catalog_of), message("x"))) == "Tom & Jerry <3"


def test_config_from_env(monkeypatch):
    for var in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_WHATSAPP_FROM"):
        monkeypatch.delenv(var, raising=False)
    assert TwilioConfig.from_env() is None
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC1")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "t")
    monkeypatch.setenv("TWILIO_WHATSAPP_FROM", "+14155238886")
    assert TwilioConfig.from_env().whatsapp_from == "whatsapp:+14155238886"


def test_sandbox_number_spaces_are_removed(monkeypatch):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC1")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "t")
    monkeypatch.setenv("TWILIO_WHATSAPP_FROM", "whatsapp:+1 415-523 8886")
    assert TwilioConfig.from_env().whatsapp_from == "whatsapp:+14155238886"
