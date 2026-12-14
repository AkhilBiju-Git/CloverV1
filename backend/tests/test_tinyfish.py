import pytest

from clover.live import tinyfish


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://www.amazon.in/Bamboo-Toothbrush/dp/B07XYZ1234?ref=sr_1", ("amazon.in", "https://www.amazon.in/dp/B07XYZ1234")),
        ("https://www.flipkart.com/brush/p/itmabc123?pid=X", ("flipkart.com", "https://www.flipkart.com/brush/p/itmabc123")),
        ("https://www.nykaa.com/some-kajal/p/123456", ("nykaa.com", "https://www.nykaa.com/some-kajal/p/123456")),
        ("https://nykaa.com/some-kajal/p/123456?skuId=1", ("nykaa.com", "https://www.nykaa.com/some-kajal/p/123456")),
        ("https://flipkart.com/brush/p/itmabc123", ("flipkart.com", "https://www.flipkart.com/brush/p/itmabc123")),
        ("https://www.amazon.in/s?k=toothbrush", None),
        ("https://evil.example/amazon.in/dp/B07XYZ1234", None),
    ],
)
def test_product_url(url, expected):
    assert tinyfish._product_url(url) == expected

