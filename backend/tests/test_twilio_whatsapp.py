from urllib.parse import urlencode

from factories import eyeliners
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clover.linkcheck import LinkChecker
from clover.twilio_whatsapp import TwilioConfig, signature, twilio_router
from clover.whatsapp import HELP_TEXT, NOT_TEXT

CONFIG = TwilioConfig(account_sid="AC123", auth_token="secret", whatsapp_from="whatsapp:+14155238886")
URL = "http://testserver/webhooks/twilio"
SENDER = "whatsapp:+919800000001"


def client(catalog_of, sent):
    catalog = catalog_of(*eyeliners())
    app = FastAPI()
    app.include_router(
        twilio_router(catalog, CONFIG, send=lambda to, body: sent.append((to, body)), links=LinkChecker(catalog))
    )
    return TestClient(app)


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
    sent = []
    c = client(catalog_of, sent)
    r = post(c, message("hi"))
    assert r.status_code == 200 and "<Response>" in r.text
    assert sent == [(SENDER, HELP_TEXT)]


def test_search_reply(catalog_of):
    sent = []
    post(client(catalog_of, sent), message("eyeliner"))
    assert sent and sent[0][1].startswith('Top picks for "eyeliner"')


def test_bad_signature_is_rejected(catalog_of):
    sent = []
    r = post(client(catalog_of, sent), message("hi"), token="wrong")
    assert r.status_code == 403 and not sent


def test_https_address_behind_a_proxy_is_accepted(catalog_of):
    sent = []
    r = post(client(catalog_of, sent), message("hi"), url=URL.replace("http://", "https://"))
    assert r.status_code == 200 and sent


def test_repeat_delivery_is_answered_once(catalog_of):
    sent = []
    c = client(catalog_of, sent)
    post(c, message("hi"))
    post(c, message("hi"))
    assert len(sent) == 1


def test_media_only_message(catalog_of):
    sent = []
    post(client(catalog_of, sent), message("", NumMedia="1"))
    assert sent == [(SENDER, NOT_TEXT)]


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
