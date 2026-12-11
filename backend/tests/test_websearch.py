import json

from factories import eyeliners
from fastapi.testclient import TestClient

from clover.api import create_app
from clover.linkcheck import LinkChecker, live_store
from clover.live.storepage import FetchError, Page
from clover.live.websearch import LiveSearcher
from clover.models import Weights
from clover.search import run_search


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

    def fake_discover(query, parsed, category):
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
        discover=lambda *_: [url],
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
        discover=lambda *_: [liner_url],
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
