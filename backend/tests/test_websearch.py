import json

import pytest
from factories import eyeliners, make_product, offline
from fastapi.testclient import TestClient

from clover.api import create_app
from clover.linkcheck import LinkChecker, live_store
from clover.live.storepage import FetchError, Page
from clover.cache import TTLCache
from clover.live.websearch import MAX_CANDIDATES, MORE_CANDIDATES, LiveSearcher, _merge_same_products
from clover.models import Weights
from clover.search import parse_query, run_search


def jsonld_page(name: str, brand: str, price: float, description: str = "") -> str:
    product = {
        "@type": "Product",
        "name": name,
        "brand": {"@type": "Brand", "name": brand},
        "description": description,
        "offers": {"@type": "Offer", "price": price, "availability": "http://schema.org/InStock"},
        "aggregateRating": {"ratingValue": 4.3, "ratingCount": 120},
    }
    return f'<script type="application/ld+json">{json.dumps([product])}</script>'


def test_live_search_discovers_audits_merges_and_caches(catalog_of):
    catalog = catalog_of(*eyeliners())
    nykaa_url = "https://www.nykaa.com/beco-bamboo-toothbrush/p/1001"
    flipkart_url = "https://www.flipkart.com/beco-bamboo-toothbrush/p/itm1001"
    wrong_type_url = "https://www.nykaa.com/herbal-toothpaste/p/1002"
    eco_url = "https://letsbeco.com/products/bamboo-toothbrush"

    pages = {
        nykaa_url: Page(url=nykaa_url, html=jsonld_page("Beco Bamboo Toothbrush", "Beco", 149, "Natural bamboo")),
        flipkart_url: Page(url=flipkart_url, html=jsonld_page("Beco Bamboo Toothbrush", "Beco", 129)),
        wrong_type_url: Page(url=wrong_type_url, html=jsonld_page("Herbal Toothpaste", "Beco", 99)),
        eco_url: Page(url=eco_url, html=jsonld_page("Beco Charcoal Bamboo Toothbrush", "Beco", 180)),
    }
    fetched: list[str] = []
    discovered: list[str] = []

    def fake_discover(query, parsed, category, **_):
        discovered.append(query)
        return [nykaa_url, flipkart_url, wrong_type_url, eco_url]

    def fake_fetch(url, allowed=None, timeout=None):
        fetched.append(url)
        if url not in pages:
            raise FetchError("HTTP 404")
        return pages[url]

    live = LiveSearcher(catalog, fetch=fake_fetch, discover=fake_discover)
    res1 = run_search(catalog, "toothbrush", None, Weights(), 10, live=live)
    assert len(res1.results) == 2
    assert res1.message and "Live results" in res1.message

    # Nykaa + Flipkart listings for the same product merged into one entry, cheapest first.
    merged = next(r for r in res1.results if r.name == "Beco Bamboo Toothbrush")
    assert [o.store for o in merged.offers] == ["flipkart", "nykaa"]
    assert merged.best_offer.price == 129

    # Cached on repeat search.
    res2 = run_search(catalog, "Toothbrush", None, Weights(), 10, live=live)
    assert len(res2.results) == 2
    assert len(discovered) == 1
    assert len(fetched) == 4


def test_api_search_uses_live_fallback_when_snapshot_lacks_matches(catalog_of):
    catalog = catalog_of(*eyeliners())
    url = "https://www.flipkart.com/eco-face-wash/p/itm999"
    pages = {url: Page(url=url, html=jsonld_page("Eco Gentle Face Wash (100 ml)", "PureCo", 299))}

    live = LiveSearcher(
        catalog,
        fetch=lambda u, allowed=None, timeout=None: pages[u],
        discover=lambda *_, **__: [url],
    )
    client = TestClient(create_app(catalog, links=LinkChecker(catalog, fetch=lambda *a, **kw: pages[url]), live=live))

    # Missing from snapshot -> triggers live search.
    res = client.get("/api/search", params={"q": "face wash"})
    assert res.status_code == 200
    body = res.json()
    assert len(body["results"]) == 1
    assert body["results"][0]["name"] == "Eco Gentle Face Wash (100 ml)"
    assert body["stores_scanned"] == ["Flipkart"]

    # Already has 3 matches in snapshot -> no live call needed unless more=true.
    res_snap = client.get("/api/search", params={"q": "organic eyeliner"})
    assert res_snap.status_code == 200
    assert len(res_snap.json()["results"]) == 3

    liner_url = "https://www.nykaa.com/extra-liner/p/999"
    pages[liner_url] = Page(url=liner_url, html=jsonld_page("Extra Live Eyeliner", "PureCo", 199))
    live_more = LiveSearcher(
        catalog,
        fetch=lambda u, allowed=None, timeout=None: pages[u],
        discover=lambda *_, **__: [liner_url],
    )
    client_more = TestClient(create_app(catalog, links=LinkChecker(catalog, fetch=lambda *a, **kw: pages[liner_url]), live=live_more))
    res_more = client_more.get("/api/search", params={"q": "organic eyeliner", "more": "true", "limit": 50})
    assert res_more.status_code == 200
    assert res_more.json()["total_results"] == 4
    assert len(res_more.json()["results"]) == 4


def test_supported_eco_brand_hosts_are_recognized():
    assert live_store("https://www.amazon.in/dp/B07W77TJZP") == "amazon_in"
    assert live_store("https://amzn.in/d/abc123") == "amazon_in"
    assert live_store("https://letsbeco.com/products/bamboo-toothbrush") == "letsbeco.com"
    assert live_store("https://beminimalist.co/products/spf-50") == "beminimalist.co"
    assert live_store("https://www.barenecessities.in/products/soap") == "barenecessities.in"
    assert live_store("https://www.brownliving.in/products/bamboo-toothbrush") == "brownliving.in"
    assert live_store("https://soultree.in/products/kajal") == "soultree.in"
    assert live_store("https://www.thebetterhome.com/products/cleaner") == "thebetterhome.com"
    assert live_store("https://www.myntra.com/123") is None


def _toothbrush(name: str, brand: str = "Beco", store: str = "nykaa", **fields):
    return make_product(
        name, name=name, brand=brand, category="personal_care", product_type="toothbrush", quantity=None,
        store=store, live=True, **fields,
    )


def test_merge_ignores_title_padding_but_keeps_variants_and_packs_apart():
    base = _toothbrush("Beco Bamboo Toothbrush Soft")
    padded = _toothbrush("Beco Bamboo Toothbrush Soft for Adults, Biodegradable (Pack of 1)", store="flipkart",
                         certifications=[{"id": "fsc", "verified": False}])
    variant = _toothbrush("Beco Charcoal Bamboo Toothbrush Soft", store="amazon_in")
    pack = _toothbrush("Beco Bamboo Toothbrush Soft - Pack of 4", store="amazon_in")
    other_brand = _toothbrush("Bamboo Toothbrush Soft", brand="Rusabl", store="amazon_in")
    merged = _merge_same_products([base, padded, variant, pack, other_brand])
    assert len(merged) == 4
    assert [l.store for l in merged[0].listings] == ["nykaa", "flipkart"]
    assert [c.id for c in merged[0].certifications] == ["fsc"]


def test_empty_live_results_are_cached_and_more_reaches_any_discoverer(catalog_of):
    catalog = catalog_of(*eyeliners())
    calls: list[int] = []

    def discover(query, parsed, category, *, max_candidates):
        calls.append(max_candidates)
        return []

    live = LiveSearcher(catalog, fetch=offline, discover=discover)
    parsed = parse_query("toothbrush", catalog.rulebook)
    assert live.search("toothbrush", parsed) == []
    assert live.search("toothbrush", parsed) == []  # a blocked/empty search isn't retried on every request
    assert live.search("toothbrush", parsed, more=True) == []
    assert calls == [MAX_CANDIDATES, MORE_CANDIDATES]


def test_cache_survives_a_new_searcher(catalog_of, tmp_path):
    catalog = catalog_of(*eyeliners())
    url = "https://www.nykaa.com/beco-bamboo-toothbrush/p/1001"
    page = Page(url=url, html=jsonld_page("Beco Bamboo Toothbrush", "Beco", 149, "FSC certified bamboo"))
    parsed = parse_query("toothbrush", catalog.rulebook)
    first = LiveSearcher(catalog, fetch=lambda *a, **kw: page, discover=lambda *a, **kw: [url],
                         cache=TTLCache(tmp_path / "c.sqlite3"))
    found = first.search("toothbrush", parsed)
    assert [p.name for p in found] == ["Beco Bamboo Toothbrush"]
    assert found[0].live and [c.id for c in found[0].certifications] == []  # FSC doesn't apply to personal care

    second = LiveSearcher(catalog, fetch=offline, discover=lambda *a, **kw: [], cache=TTLCache(tmp_path / "c.sqlite3"))
    assert second.search("toothbrush", parsed) == found


def test_link_check_adds_the_same_product_from_other_stores(catalog_of):
    catalog = catalog_of(*eyeliners())
    nykaa_url = "https://www.nykaa.com/beco-bamboo-toothbrush/p/1001"
    flipkart_url = "https://www.flipkart.com/beco-bamboo-toothbrush/p/itm1001"
    pages = {
        nykaa_url: Page(url=nykaa_url, html=jsonld_page("Beco Bamboo Toothbrush", "Beco", 149)),
        flipkart_url: Page(url=flipkart_url, html=jsonld_page("Beco Bamboo Toothbrush for Adults", "Beco", 129)),
    }
    fetch = lambda url, **kw: pages[url]  # noqa: E731
    live = LiveSearcher(catalog, fetch=fetch, discover=lambda *a, **kw: [flipkart_url, nykaa_url])
    result = LinkChecker(catalog, fetch=fetch, live=live).check(nykaa_url, Weights())
    assert result.source == "live"
    assert [o.store for o in result.product.offers] == ["flipkart", "nykaa"]
    assert result.product.live and result.product.eco.verdict in ("not_checked", "no_claims")


def test_off_topic_search_says_what_clover_covers(catalog_of):
    catalog = catalog_of(*eyeliners())
    res = run_search(catalog, "iphone", None, Weights(), 10, live=LiveSearcher.offline(catalog))
    assert not res.results
    assert "Clover knows" in res.message and "appliances" in res.message


def test_live_link_check_suggests_live_alternatives_of_the_same_type(catalog_of):
    catalog = catalog_of(*eyeliners())  # the snapshot has no toothbrushes
    pasted = "https://www.amazon.in/dp/B000000001"
    others = {
        "https://www.flipkart.com/greenbrush/p/itm2001": ("GreenBrush Bamboo Toothbrush", "GreenBrush", 99),
        "https://www.nykaa.com/leafy-toothbrush/p/2002": ("Leafy Toothbrush Soft", "Leafy", 120),
        "https://www.nykaa.com/leafy-shampoo/p/2003": ("Leafy Herbal Shampoo", "Leafy", 220),  # another type
    }
    pages = {pasted: Page(url=pasted, html=jsonld_page("PlainCo Toothbrush Medium", "PlainCo", 150))}
    pages |= {u: Page(url=u, html=jsonld_page(*v)) for u, v in others.items()}
    fetch = lambda url, **kw: pages[url]  # noqa: E731
    live = LiveSearcher(catalog, fetch=fetch, discover=lambda *a, **kw: list(others))
    result = LinkChecker(catalog, fetch=fetch, live=live).check(pasted, Weights())
    assert result.source == "live"
    assert {a.name for a in result.alternatives} == {"GreenBrush Bamboo Toothbrush", "Leafy Toothbrush Soft"}


def _search_titles(catalog, query, titles, brand="Acme"):
    """Names a live search keeps, given these store page titles."""
    pages = {}
    for i, title in enumerate(titles):
        url = f"https://www.nykaa.com/item/p/{3000 + i}"
        pages[url] = Page(url=url, html=jsonld_page(title, brand, 100 + i))
    live = LiveSearcher(catalog, fetch=lambda url, **kw: pages[url], discover=lambda *a, **kw: list(pages))
    return {r.name for r in run_search(catalog, query, None, Weights(), 10, live=live).results}


@pytest.mark.parametrize("query, kept, dropped", [
    ("coffee", ["Sleepy Owl Instant Coffee"], ["Organic Coffee Soap", "Ceramic Coffee Mug", "Cold Brew Coffee - Scented Candle", "Under Eye Repair Cream"]),
    ("laptop", ["HP 15 Laptop, 16 GB RAM", "Acer Aspire 3 Core i3 - (8 GB/512 GB SSD) Thin and Light Laptop"], ["Canvas Laptop Bag", "Wood Laptop Stand", "Phone Holder for Laptop",
      "Swiss Military 15.6 Laptop with USB Port and Anti Theft Pocket, 15L Backpack (Black, 25 L)"]),
    ("samsung phone", ["Samsung Galaxy M35 5G (Blue, 128 GB)"], ["Samsung Galaxy M35 5G Back Cover", "Samsung Soundbar"]),
    ("chocolate", ["Amul Dark Chocolate"], ["Swiss Beauty Softy Contour - Chocolate"]),
    ("protein powder", ["Whey Protein Powder 1 kg"], ["Certified Organic Brightening Enzyme Powder"]),
    ("running shoes for men", ["Campus Running Shoe"], ["Cotton Socks for Running Shoes", "Leather Office Shoe"]),
    ("face serum", ["Vitamin C Face Serum"], ["Gentle Face Wash"]),
    ("ice cream", ["Vanilla Ice Cream"], ["Cold Cream"]),
])
def test_any_product_can_be_searched_but_only_by_name(catalog_of, query, kept, dropped):
    assert _search_titles(catalog_of(*eyeliners()), query, kept + dropped) == set(kept)


def test_ingredient_searches_still_find_the_products_we_know(catalog_of):
    catalog = catalog_of(*eyeliners())
    assert _search_titles(catalog, "neem", ["Neem Face Wash", "Rose Soap"]) == {"Neem Face Wash"}
