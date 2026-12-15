import json

from scripts.refresh_snapshot import refresh_text

from clover.live.storepage import FetchError, PageOffer, read_details, read_offer


def ld_page(data: object) -> str:
    return f'<html><script type="application/ld+json">{json.dumps(data)}</script></html>'


def test_json_ld_product():
    """Flipkart-style: a list holding one Product with an offer and a rating."""
    html = ld_page([{
        "@type": "Product", "name": "AC",
        "offers": {"@type": "Offer", "price": 35908, "availability": "http://schema.org/InStock"},
        "aggregateRating": {"ratingValue": 4.1, "ratingCount": 15575},
    }])
    assert read_offer(html, "https://www.flipkart.com/x/p/itm1?pid=A") == PageOffer(
        price=35908, in_stock=True, rating=4.1, review_count=15575
    )


def test_json_ld_product_group_is_in_stock_if_any_size_is():
    """Shopify-style: a ProductGroup with a price per size."""
    html = ld_page({"@type": "ProductGroup", "hasVariant": [
        {"@type": "Product", "offers": {"price": "1799.00", "availability": "http://schema.org/OutOfStock"}},
        {"@type": "Product", "offers": {"price": "1799.00", "availability": "http://schema.org/InStock"}},
    ]})
    assert read_offer(html, "https://brand.example/products/tee") == PageOffer(price=1799, in_stock=True)


def nykaa_page() -> str:
    state = {"productPage": {"product": {
        "offerPrice": 744, "mrp": 1549, "inStock": True, "rating": 4.24, "ratingCount": 68747,
        "variants": [
            {"childId": "7731287", "packSize": "600ml", "offerPrice": 450, "mrp": 899, "inStock": True},
            {"childId": "2692966", "packSize": "1000ml", "offerPrice": 744, "mrp": 1549, "inStock": True},
        ],
    }}}
    return f"<script>window.__PRELOADED_STATE__ = {json.dumps(state)}</script>" + ld_page({"@type": "Product"})


def test_nykaa_sku_link_reads_that_size():
    offer = read_offer(nykaa_page(), "https://www.nykaa.com/x/p/3985404?skuId=7731287")
    assert offer == PageOffer(price=450, mrp=899, in_stock=True, rating=4.24, review_count=68747)


def test_nykaa_default_size_and_missing_size():
    assert read_offer(nykaa_page(), "https://www.nykaa.com/x/p/3985404").price == 744
    assert read_offer(nykaa_page(), "https://www.nykaa.com/x/p/3985404?skuId=999").price is None


def test_page_without_product_data():
    assert read_offer("<html>Access denied</html>", "https://example.com") == PageOffer()


SNAPSHOT = """{
  "products": [
    {
      "id": "kajal",
      "listings": [
        {"store": "nykaa", "url": "https://n.example/1", "price": 176, "mrp": 220, "rating": 4.4, "review_count": 10},
        {"store": "myntra", "url": "https://m.example/1", "price": 180},
        {"store": "flipkart", "url": "https://f.example/1", "price": 159, "rating": 4.3, "review_count": 5}
      ]
    }
  ]
}"""


def test_refresh_rewrites_only_changed_listing_lines():
    pages = {
        "https://n.example/1": PageOffer(price=176, mrp=220, in_stock=True, rating=4.43, review_count=10),
        "https://f.example/1": PageOffer(price=149, in_stock=False, rating=4.3, review_count=7),
    }
    new_text, report = refresh_text(SNAPSHOT, pages.__getitem__)
    old_lines, new_lines = SNAPSHOT.split("\n"), new_text.split("\n")
    assert [i for i, (a, b) in enumerate(zip(old_lines, new_lines)) if a != b] == [7]
    assert new_lines[7] == (
        '        {"store": "flipkart", "url": "https://f.example/1", "price": 149, "rating": 4.3, '
        '"review_count": 7, "in_stock": false}'
    )
    assert report[0] == "  same   kajal @ nykaa"
    assert report[1].startswith("  skip   kajal @ myntra")
    assert report[2] == "  update kajal @ flipkart: price 159 -> 149, in_stock True -> False, review_count 5 -> 7"
    json.loads(new_text)


def test_refresh_reports_failures_and_keeps_the_line():
    def fail(url):
        raise FetchError("HTTP 403")

    new_text, report = refresh_text(SNAPSHOT, fail)
    assert new_text == SNAPSHOT
    assert report[0] == "  FAIL   kajal @ nykaa: HTTP 403"


def test_amazon_product_html_extraction():
    html = """
    <html>
      <span id="productTitle">  Rusabl Organic Bamboo Toothbrush (Pack of 4) </span>
      <a id="bylineInfo">Visit the Rusabl Store</a>
      <div id="feature-bullets"><ul><li>100% organic bamboo and biodegradable handle</li></ul></div>
      <div id="corePriceDisplay_desktop_feature_div"><span class="a-price-whole">199</span></div>
      <div id="availability"><span>In stock</span></div>
      <span id="acrPopover" title="4.1 out of 5 stars"></span>
      <span id="acrCustomerReviewText">4,121 ratings</span>
      <img id="landingImage" data-old-hires="https://m.media-amazon.com/images/I/example.jpg" />
    </html>
    """
    url = "https://www.amazon.in/dp/B07W77TJZP"
    details = read_details(html, url)
    offer = read_offer(html, url)
    assert details.name == "Rusabl Organic Bamboo Toothbrush (Pack of 4)"
    assert details.brand == "Rusabl"
    assert "biodegradable" in details.description
    assert details.image_url == "https://m.media-amazon.com/images/I/example.jpg"
    assert offer == PageOffer(price=199, in_stock=True, rating=4.1, review_count=4121)


AMAZON_EMPTY_PRICE_BLOCK = """
  <span id="productTitle">Dove Intense Repair Shampoo, 180 ml</span>
  <span id="acrCustomerReviewText" aria-label="1,038 Reviews">(1,038)</span>
  <div id="corePrice_feature_div" data-feature-name="corePrice"></div>
  <div id="dealProgress_feature_div" data-feature-name="dealProgress"></div>
  %s
  <div data-asin="B07BDP69GH"><span class="a-price"><span class="a-offscreen">₹110.00</span>
    <span class="a-price-whole">110</span></span></div>
"""


def test_amazon_never_takes_another_products_price():
    html = AMAZON_EMPTY_PRICE_BLOCK % ""
    assert read_offer(html, "https://www.amazon.in/dp/B0C4TKPBYQ") == PageOffer()


def test_amazon_price_from_the_products_own_blocks():
    this_item = """<span> This item: </span><span>Dove</span><div id="ProductSpecs-1">
      <span class="a-offscreen">₹405.50</span></div><div id="ProductTitle-2"></div>"""
    new_from = """<a id="aod-ingress-link" href="#">New (6) from <span class="a-offscreen">₹185.00</span></a>
      <input id="add-to-cart-button">"""
    url = "https://www.amazon.in/dp/B0C4TKPBYQ"
    assert read_offer(AMAZON_EMPTY_PRICE_BLOCK % this_item, url).price == 405.5
    assert read_offer(AMAZON_EMPTY_PRICE_BLOCK % new_from, url) == PageOffer(price=185, in_stock=True, review_count=1038)
