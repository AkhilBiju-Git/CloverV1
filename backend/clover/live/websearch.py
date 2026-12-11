"""Live internet search fallback: discovers products across Indian stores and audits them with the rulebook."""

import re
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote_plus

import httpx2
from rapidfuzz import fuzz

from ..catalog import Catalog, canonical_url
from ..linkcheck import build_live_product, live_store
from ..models import Product
from ..rulebook import LiveStore, load_live_stores, normalize
from ..search import ParsedQuery
from .storepage import USER_AGENT, FetchError, Page, fetch_page

SHOPIFY_ECO_STORES: tuple[LiveStore, ...] = load_live_stores().shopify_stores
DISCOVERY_TIMEOUT = 6.0
PAGE_TIMEOUT = 7.0
MAX_CANDIDATES = 28
CACHE_SECONDS = 30 * 60
CACHE_SIZE = 64

_AMAZON_LINK = re.compile(r'/dp/([A-Z0-9]{10})')
_FLIPKART_LINK = re.compile(r'/[^"\'\s>]+/p/itm[0-9a-zA-Z]+')
_NYKAA_LINK = re.compile(r'/[^"\'\s>]+/p/\d+')
_ECO_HINTS = frozenset("eco organic natural bamboo biodegradable compostable herbal vegan sustainable".split())

Discoverer = Callable[[str, ParsedQuery, str | None], list[str]]


def _amazon_urls(query: str, client: httpx2.Client, limit: int = 4) -> list[str]:
    try:
        r = client.get(f"https://www.amazon.in/s?k={quote_plus(query)}")
    except httpx2.HTTPError:
        return []
    if r.status_code >= 400 or "validateCaptcha" in r.text:
        return []
    asins = dict.fromkeys(_AMAZON_LINK.findall(r.text))
    return [f"https://www.amazon.in/dp/{asin}" for asin in list(asins)[:limit]]


def _flipkart_urls(query: str, client: httpx2.Client, limit: int = 4) -> list[str]:
    try:
        r = client.get(f"https://www.flipkart.com/search?q={quote_plus(query)}")
    except httpx2.HTTPError:
        return []
    if r.status_code >= 400:
        return []
    paths = dict.fromkeys(_FLIPKART_LINK.findall(r.text))
    return [f"https://www.flipkart.com{path}" for path in list(paths)[:limit]]


def _nykaa_urls(query: str, client: httpx2.Client, limit: int = 4) -> list[str]:
    try:
        r = client.get(f"https://www.nykaa.com/search/result/?q={quote_plus(query)}")
    except httpx2.HTTPError:
        return []
    if r.status_code >= 400:
        return []
    paths = [
        p for p in dict.fromkeys(_NYKAA_LINK.findall(r.text))
        if "/reviews" not in p and "/questions" not in p
    ]
    return [f"https://www.nykaa.com{path}" for path in paths[:limit]]


def _shopify_urls(domain: str, query: str, client: httpx2.Client, limit: int = 2) -> list[str]:
    try:
        r = client.get(
            f"https://{domain}/search/suggest.json?q={quote_plus(query)}&resources[type]=product&resources[limit]={limit}"
        )
        if r.status_code >= 400:
            return []
        products = r.json().get("resources", {}).get("results", {}).get("products", [])
    except (httpx2.HTTPError, ValueError, AttributeError):
        return []
    urls = []
    for item in products:
        path = (item.get("url") or "").split("?")[0]
        if path.startswith("/products/"):
            urls.append(f"https://{domain}{path}")
    return urls[:limit]


def _interleave(groups: list[list[str]], limit: int) -> list[str]:
    """Take URLs round-robin across stores, deduplicated by canonical_url."""
    out: list[str] = []
    seen: set[str] = set()
    idx = 0
    while len(out) < limit:
        progressed = False
        for group in groups:
            if idx < len(group):
                progressed = True
                url = group[idx]
                key = canonical_url(url)
                if key not in seen:
                    seen.add(key)
                    out.append(url)
                    if len(out) >= limit:
                        break
        if not progressed:
            break
        idx += 1
    return out


def _select_shopify_stores(active_category: str | None) -> list[str]:
    """Pick category-matching stores (plus general stores), keeping discovery fast."""
    if not active_category:
        return [s.domain for s in SHOPIFY_ECO_STORES[:10]]
    return [s.domain for s in SHOPIFY_ECO_STORES if not s.categories or active_category in s.categories]


def discover_product_urls(
    query: str, parsed: ParsedQuery, category: str | None = None, *, max_candidates: int = MAX_CANDIDATES
) -> list[str]:
    """Search Indian stores and eco D2C brands concurrently for candidate product URLs."""
    words = set(normalize(query).split())
    has_eco_hint = bool(words & _ECO_HINTS)
    shopify_query = (
        " ".join(pt.replace("_", " ") for _, pt in parsed.product_types)
        if parsed.product_types
        else (parsed.terms or query)
    )
    active_category = category or parsed.category
    per_store = 6 if max_candidates > MAX_CANDIDATES else 4
    shopify_limit = 3 if max_candidates > MAX_CANDIDATES else 2

    with httpx2.Client(
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/json", "Accept-Language": "en-IN,en;q=0.9"},
        timeout=DISCOVERY_TIMEOUT,
        follow_redirects=True,
    ) as client:
        tasks: list[Callable[[], list[str]]] = [
            lambda q=query, lim=per_store: _nykaa_urls(q, client, limit=lim),
            lambda q=query, lim=per_store: _flipkart_urls(q, client, limit=lim),
            lambda q=query, lim=per_store: _amazon_urls(q, client, limit=lim),
        ]
        if not has_eco_hint:
            eco_q = f"eco organic {query}"
            tasks.append(lambda q=eco_q: _nykaa_urls(q, client, limit=4))
            tasks.append(lambda q=eco_q: _flipkart_urls(q, client, limit=4))
            tasks.append(lambda q=eco_q: _amazon_urls(q, client, limit=4))
        if active_category != "appliances" and shopify_query:
            for domain in _select_shopify_stores(active_category):
                tasks.append(lambda d=domain, q=shopify_query, lim=shopify_limit: _shopify_urls(d, q, client, limit=lim))

        with ThreadPoolExecutor(max_workers=min(12, len(tasks))) as pool:
            groups = list(pool.map(lambda fn: fn(), tasks))

    return _interleave(groups, max_candidates)


def _merge_same_products(products: list[Product]) -> list[Product]:
    """Combine listings for the same product found on multiple stores."""
    merged: list[Product] = []
    for prod in products:
        prod_name = normalize(prod.name)
        target = next(
            (
                existing for existing in merged
                if existing.category == prod.category
                and existing.product_type == prod.product_type
                and fuzz.token_sort_ratio(normalize(existing.name), prod_name) >= 88
            ),
            None,
        )
        if target is None:
            merged.append(prod.model_copy(deep=True))
            continue
        existing_stores = {l.store for l in target.listings}
        for listing in prod.listings:
            if listing.store not in existing_stores:
                target.listings.append(listing)
                existing_stores.add(listing.store)
        for claim in prod.claims:
            if claim not in target.claims:
                target.claims.append(claim)
    return merged


class LiveSearcher:
    """Discovers and audits live store products when the local snapshot lacks matches."""

    def __init__(
        self,
        catalog: Catalog,
        fetch: Callable[..., Page] = fetch_page,
        discover: Discoverer = discover_product_urls,
    ):
        self.catalog = catalog
        self.fetch = fetch
        self.discover = discover
        self._cache: OrderedDict[tuple[str, str | None], tuple[float, list[Product]]] = OrderedDict()

    @classmethod
    def offline(cls, catalog: Catalog) -> "LiveSearcher":
        """A no-network instance for offline unit tests."""
        return cls(catalog, fetch=lambda *a, **kw: (_ for _ in ()).throw(FetchError("offline")), discover=lambda *_: [])

    def search(
        self, query: str, parsed: ParsedQuery, category: str | None = None, *, more: bool = False
    ) -> list[Product]:
        key = (normalize(query), category, more)
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return hit[1]

        if self.discover is discover_product_urls:
            urls = discover_product_urls(
                query, parsed, category, max_candidates=44 if more else MAX_CANDIDATES
            )
        else:
            urls = self.discover(query, parsed, category)
        if not urls:
            return []

        def fetch_one(url: str) -> Product | None:
            known = self.catalog.find_by_url(url)
            if known is not None:
                return known
            try:
                page = self.fetch(url, allowed=lambda u: live_store(u) is not None, timeout=PAGE_TIMEOUT)
            except FetchError:
                return None
            known = self.catalog.find_by_url(page.url)
            if known is not None:
                return known
            product, _ = build_live_product(
                page,
                self.catalog,
                fallback_store=live_store(url),
                category_filter=category,
                allowed_types=parsed.product_types,
            )
            if product is None:
                return None
            if not parsed.product_types and parsed.terms:
                haystack = normalize(f"{product.brand} {product.name} {product.product_type.replace('_', ' ')}")
                if fuzz.token_set_ratio(parsed.terms, haystack) < 65:
                    return None
            return product

        with ThreadPoolExecutor(max_workers=min(12, len(urls))) as pool:
            fetched = [p for p in pool.map(fetch_one, urls) if p is not None]

        products = _merge_same_products(fetched)
        if products:
            self._cache[key] = (time.monotonic(), products)
            while len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        return products
