import pytest

from clover.live import tinyfish
from clover.live.storepage import FetchError, Page


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://www.amazon.in/Bamboo-Toothbrush/dp/B07XYZ1234?ref=sr_1", ("amazon.in", "https://www.amazon.in/dp/B07XYZ1234")),
        ("https://www.flipkart.com/brush/p/itmabc123?pid=X", ("flipkart.com", "https://www.flipkart.com/brush/p/itmabc123")),
        ("https://www.nykaa.com/some-kajal/p/123456", ("nykaa.com", "https://www.nykaa.com/some-kajal/p/123456")),
        ("https://www.amazon.in/s?k=toothbrush", None),
        ("https://evil.example/amazon.in/dp/B07XYZ1234", None),
    ],
)
def test_product_url(url, expected):
    assert tinyfish._product_url(url) == expected


def _blocked(url, **kw):
    raise FetchError("HTTP 503")


def test_fallback_retries_blocked_marketplace_page(monkeypatch):
    monkeypatch.setattr(tinyfish, "fetch_via_tinyfish", lambda url, key, timeout: Page(url=url, html="<html>ok</html>"))
    fetch = tinyfish.with_tinyfish_fallback("k", fetch=_blocked)
    assert fetch("https://www.amazon.in/dp/B07XYZ1234", allowed=lambda u: True).html == "<html>ok</html>"


def test_fallback_skips_other_stores_and_disallowed_redirects(monkeypatch):
    monkeypatch.setattr(tinyfish, "fetch_via_tinyfish", lambda url, key, timeout: Page(url="https://evil.example/", html=""))
    fetch = tinyfish.with_tinyfish_fallback("k", fetch=_blocked)
    with pytest.raises(FetchError):
        fetch("https://someecostore.in/products/brush", allowed=lambda u: True)
    with pytest.raises(FetchError, match="outside"):
        fetch("https://www.amazon.in/dp/B07XYZ1234", allowed=lambda u: "amazon.in" in u)
