import json

import httpx2
import pytest
from factories import eyeliners, offline

from clover.linkcheck import LIVE_NOTE, NOT_SUPPORTED, UNREACHABLE, LinkChecker, _is_accessory, main_part, live_store
from clover.live.storepage import FetchError, Page, fetch_page
from clover.models import Weights
from clover.rulebook import load_rulebook
from clover.search import parse_query

LIVE_URL = "https://www.flipkart.com/brightlash-liner/p/itmlive0001?pid=LIVE1"


def flipkart_page(name: str, price: float = 249) -> str:
    """A page shaped like Flipkart's: one JSON-LD Product, boilerplate description (brands are made up)."""
    product = {
        "@type": "Product", "name": name, "brand": {"@type": "Brand", "name": "BrightLash"},
        "description": "Flipkart.com: Only Genuine Products. 30 Day Replacement Guarantee.",
        "offers": {"@type": "Offer", "price": price, "availability": "http://schema.org/InStock"},
        "aggregateRating": {"ratingValue": 3.9, "ratingCount": 812},
    }
    return f'<script type="application/ld+json">{json.dumps([product])}</script>'


class FakeStore:
    """Serves made-up pages by URL and records what was fetched."""

    def __init__(self, pages: dict[str, Page]):
        self.pages, self.fetched = pages, []

    def __call__(self, url, allowed=None, timeout=None):
        self.fetched.append(url)
        if url not in self.pages:
            raise FetchError("HTTP 404")
        return self.pages[url]


@pytest.fixture
def catalog(catalog_of):
    return catalog_of(*eyeliners())


@pytest.mark.parametrize("url, store", [
    ("https://www.flipkart.com/x/p/itm1", "flipkart"),
    ("https://dl.flipkart.com/s/AbCd12", "flipkart"),
    ("https://www.nykaa.com/x/p/1?skuId=2", "nykaa"),
    ("https://www.myntra.com/123", None),  # refuses automated requests
    ("https://evil.example/www.flipkart.com", None),
    ("https://flipkart.com.evil.example/x", None),
    ("https://www.flipkart.com:8443/x", None),
    ("http://169.254.169.254/latest", None),
    ("file:///etc/passwd", None),
])
def test_only_known_store_hosts_are_fetched(url, store):
    assert live_store(url) == store


def test_unsupported_link_is_not_fetched(catalog):
    store = FakeStore({})
    result = LinkChecker(catalog, fetch=store).check("https://example.com/item", Weights())
    assert (result.found, result.message, store.fetched) == (False, NOT_SUPPORTED, [])


def test_redirect_to_another_host_is_refused():
    def handler(request):
        return httpx2.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data"})

    with httpx2.Client(transport=httpx2.MockTransport(handler)) as client:
        with pytest.raises(FetchError, match="not a store we can check"):
            fetch_page("https://dl.flipkart.com/s/x", allowed=lambda u: live_store(u) is not None, client=client)


def test_share_link_leading_to_a_snapshot_product(catalog):
    final = "https://www.flipkart.com/purenova-liner/p/itmabc123?pid=X&affid=share"
    store = FakeStore({"https://dl.flipkart.com/s/Ab12": Page(url=final, html="")})
    result = LinkChecker(catalog, fetch=store).check("https://dl.flipkart.com/s/Ab12", Weights())
    assert (result.found, result.source, result.product.id) == (True, "snapshot", "chemical-free")
    assert result.message is None


def test_live_product_is_audited_and_compared(catalog):
    store = FakeStore({LIVE_URL: Page(url=LIVE_URL, html=flipkart_page("BrightLash Chemical Free Eyeliner (4 ml)"))})
    result = LinkChecker(catalog, fetch=store).check(LIVE_URL, Weights())
    assert (result.found, result.source, result.message) == (True, "live", LIVE_NOTE)
    p = result.product
    assert (p.brand, p.category, p.product_type, p.quantity.value, p.quantity.unit) == (
        "BrightLash", "makeup", "eyeliner", 4, "ml"
    )
    assert (p.best_offer.price, p.best_offer.store_name, p.rating.value, p.rating.count) == (249, "Flipkart", 3.9, 812)
    assert p.eco.verdict == "misleading"  # "Chemical Free" can't be true
    assert [a.id for a in result.alternatives][0] == "certified"


def test_live_results_are_cached(catalog):
    store = FakeStore({LIVE_URL: Page(url=LIVE_URL, html=flipkart_page("BrightLash Eyeliner"))})
    links = LinkChecker(catalog, fetch=store)
    links.check(LIVE_URL, Weights())
    links.check(LIVE_URL, Weights())
    assert store.fetched == [LIVE_URL]


def test_product_type_we_do_not_list_is_still_checked(catalog):
    store = FakeStore({LIVE_URL: Page(url=LIVE_URL, html=flipkart_page("BrightLash Wireless Earbuds"))})
    result = LinkChecker(catalog, fetch=store).check(LIVE_URL, Weights())
    assert result.found and (result.product.category, result.product.product_type) == ("general", "other")
    assert result.alternatives == []


def test_page_we_cannot_use(catalog):
    assert LinkChecker(catalog, fetch=offline).check(LIVE_URL, Weights()).message == UNREACHABLE


def test_live_page_naming_a_certification_gets_half_credit(catalog):
    html = flipkart_page("BrightLash Organic Eyeliner, COSMOS Certified Organic").replace(
        "Flipkart.com: Only Genuine Products.", "Leaping Bunny approved. Flipkart.com: Only Genuine Products."
    )
    result = LinkChecker(catalog, fetch=FakeStore({LIVE_URL: Page(url=LIVE_URL, html=html)})).check(LIVE_URL, Weights())
    eco = result.product.eco
    assert {c.id for c in eco.certifications} == {"cosmos_organic", "leaping_bunny"}
    assert not any(c.verified for c in eco.certifications)
    assert eco.verdict == "not_checked"
    assert eco.score == 40 + 20 + 5  # COSMOS 40 and Leaping Bunny 20 at half, the second at its diminished weight


@pytest.mark.parametrize(
    "name, wanted, kept",
    [
        ("Samsung 189 L 5 Star Refrigerator with Digital Inverter, Single Door", "refrigerator", True),
        ("Godrej, 380 L Frost Free Double Door Refrigerator", "refrigerator", True),
        ("Kuber Industries Small Refrigerator Storage Crisper Container", "refrigerator", False),
        ("Swiss Military 15.4 Laptop with Organizer and Bottle Holder, 15L Backpack", "water_bottle", False),
        ("Natural Bath Loofah, Body Sponge, Scrubber for Men & Women", "scrubber", False),
        ("Bamboo Toothbrush (Pack of 4) - Charcoal bristles", "toothbrush", True),
        ("Bamboo Toothbrush Holder - Wall Mounted", "toothbrush", False),
    ],
)
def test_live_type_comes_from_the_main_part_of_the_title(name, wanted, kept):
    rb = load_rulebook()
    head = main_part(name)
    types = [t for t in parse_query(head, rb).product_types if t[1] == wanted]
    assert (bool(types) and not _is_accessory(head, rb, *types[0])) is kept
