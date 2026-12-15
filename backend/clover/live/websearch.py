"""Live internet search fallback: discovers products across Indian stores and audits them with the rulebook."""

import json
import os
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote_plus

import httpx2
from rapidfuzz import fuzz

from ..cache import TTLCache
from ..catalog import Catalog, canonical_url
from ..linkcheck import build_live_product, is_accessory_for, live_store, main_part
from ..models import Listing, Product
from ..rulebook import LiveStore, load_live_stores, normalize
from ..search import OTHER, ParsedQuery, names_product
from . import tinyfish
from .storepage import USER_AGENT, FetchError, Page, fetch_page

SHOPIFY_ECO_STORES: tuple[LiveStore, ...] = load_live_stores().shopify_stores
DISCOVERY_TIMEOUT = 6.0
PAGE_TIMEOUT = 7.0
MAX_CANDIDATES = 28
MORE_CANDIDATES = 44
OTHER_CANDIDATES = 36  # searches we have no product type for: more pages, since fewer of them match
CACHE_SECONDS = int(float(os.environ.get("CLOVER_CACHE_HOURS") or 6) * 60 * 60)
EMPTY_CACHE_SECONDS = 10 * 60  # a blocked or empty search is retried sooner, but not on every request

_AMAZON_LINK = re.compile(r'/dp/([A-Z0-9]{10})')
_FLIPKART_LINK = re.compile(r'/[^"\'\s>]+/p/itm[0-9a-zA-Z]+')
_NYKAA_LINK = re.compile(r'/[^"\'\s>]+/p/\d+')
_ECO_HINTS = frozenset("eco organic natural bamboo biodegradable compostable herbal vegan sustainable".split())

Discoverer = Callable[..., list[str]]  # (query, parsed, category, *, max_candidates) -> product URLs
_PACK = re.compile(r"\b(?:pack|set|combo) of (\d+)\b|\b(\d+)\s*(?:pcs|pieces|pc|count)\b")
_BUNDLE_WORDS = frozenset("and with combo kit set plus gift".split())
_NOISE = re.compile(
    r"\(.*?\)|\[.*?\]|\b(?:pack|set|combo) of \d+\b|\b\d+(?:\.\d+)?\s*(?:ml|l|ltr|g|gm|kg|pcs|pieces|pc|count)\b"
)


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
    if not active_category:  # could be anything: the stores that sell a bit of everything, then a few others
        broad = [s.domain for s in SHOPIFY_ECO_STORES if not s.categories or len(s.categories) >= 3]
        return list(dict.fromkeys([*broad, *(s.domain for s in SHOPIFY_ECO_STORES[:5])]))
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
    shopify_limit = 3 if max_candidates >= MORE_CANDIDATES else 2

    with httpx2.Client(
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/json", "Accept-Language": "en-IN,en;q=0.9"},
        timeout=DISCOVERY_TIMEOUT,
        follow_redirects=True,
    ) as client:
        queries = [query] if has_eco_hint else [query, f"eco organic {query}"]
        tasks: list[Callable[[], list[str]]] = []
        key = tinyfish.api_key()
        with ThreadPoolExecutor(max_workers=len(queries)) as pool:
            found = list(pool.map(lambda q: tinyfish.search_marketplaces(q, key), queries)) if key else []
        if found and all(groups is not None for groups in found):
            for groups in found:  # TinyFish found marketplace links; no need to scrape their search pages
                tasks.extend(lambda g=g, lim=per_store: g[:lim] for g in groups)
        else:
            for i, q in enumerate(queries):
                lim = per_store if i == 0 else 4
                tasks.append(lambda q=q, lim=lim: _nykaa_urls(q, client, limit=lim))
                tasks.append(lambda q=q, lim=lim: _flipkart_urls(q, client, limit=lim))
                tasks.append(lambda q=q, lim=lim: _amazon_urls(q, client, limit=lim))
        if active_category != "appliances" and shopify_query:
            for domain in _select_shopify_stores(active_category):
                tasks.append(lambda d=domain, q=shopify_query, lim=shopify_limit: _shopify_urls(d, q, client, limit=lim))

        with ThreadPoolExecutor(max_workers=min(12, len(tasks))) as pool:
            groups = list(pool.map(lambda fn: fn(), tasks))

    return _interleave(groups, max_candidates)


def _pack_count(name: str) -> int:
    m = _PACK.search(name.lower())
    return int(m.group(1) or m.group(2)) if m else 1


def _core_name(product: Product) -> str:
    """The name without the brand, pack sizes, bracketed extras and punctuation (stores pad titles differently)."""
    text = _NOISE.sub(" ", product.name.lower())
    text = re.sub(r"[^\w\s]", " ", text)
    brand = set(normalize(product.brand).split())
    return " ".join(w for w in normalize(text).split() if w not in brand)


def _same_product(a: Product, b: Product) -> bool:
    if (a.category, a.product_type) != (b.category, b.product_type):
        return False
    if a.quantity and b.quantity and a.quantity != b.quantity:
        return False
    if _pack_count(a.name) != _pack_count(b.name):
        return False
    core_a, core_b = _core_name(a), _core_name(b)
    brand_a, brand_b = normalize(a.brand), normalize(b.brand)
    known = "unknown brand" not in (brand_a, brand_b)
    if known and fuzz.partial_ratio(brand_a, brand_b) < 90:
        return False
    if fuzz.token_sort_ratio(core_a, core_b) >= 88:
        return True
    # Stores pad titles with SEO words ("... Shampoo for Hair Growth & Hair Fall Control"): the same product's
    # shorter title is then a prefix of the longer one. Extras that make it a bundle don't count.
    short, long = sorted((core_a.split(), core_b.split()), key=len)
    return (
        known and len(short) >= 2 and long[: len(short)] == short
        and not _BUNDLE_WORDS.intersection(long[len(short):])
    )


def _merge_same_products(products: list[Product]) -> list[Product]:
    """Combine listings for the same product found on multiple stores."""
    merged: list[Product] = []
    for prod in products:
        target = next((existing for existing in merged if _same_product(existing, prod)), None)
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
        known_certs = {c.id for c in target.certifications}
        target.certifications.extend(c for c in prod.certifications if c.id not in known_certs)
    return merged


class LiveSearcher:
    """Discovers and audits live store products when the local snapshot lacks matches."""

    def __init__(
        self,
        catalog: Catalog,
        fetch: Callable[..., Page] = fetch_page,
        discover: Discoverer = discover_product_urls,
        cache: TTLCache | None = None,
    ):
        self.catalog = catalog
        self.fetch = fetch
        self.discover = discover
        self._cache = cache or TTLCache()

    @classmethod
    def offline(cls, catalog: Catalog) -> "LiveSearcher":
        """A no-network instance for offline unit tests."""
        return cls(
            catalog, fetch=lambda *a, **kw: (_ for _ in ()).throw(FetchError("offline")), discover=lambda *a, **kw: []
        )

    def other_listings(self, product: Product) -> list[Listing]:
        """Listings of the same product on other stores, for a product read from one store's page."""
        brand = "" if normalize(product.brand) == "unknown brand" else product.brand
        query = f"{brand} {_core_name(product)}".strip()
        parsed = ParsedQuery(
            category=product.category, product_types=((product.category, product.product_type),), terms=""
        )
        stores = {l.store for l in product.listings}
        out: list[Listing] = []
        for other in self.search(query, parsed, product.category):
            if other.id == product.id or not _same_product(product, other):
                continue
            for listing in other.listings:
                if listing.store not in stores:
                    out.append(listing)
                    stores.add(listing.store)
        return out

    def search(
        self, query: str, parsed: ParsedQuery, category: str | None = None, *, more: bool = False
    ) -> list[Product]:
        key = "search3:" + json.dumps([normalize(query), category, more])
        hit = self._cache.get(key)
        if hit is not None:
            return [Product.model_validate(p) for p in hit]
        products = self._search(query, parsed, category, more)
        self._cache.set(
            key, [p.model_dump(mode="json") for p in products], CACHE_SECONDS if products else EMPTY_CACHE_SECONDS
        )
        return products

    def _search(self, query: str, parsed: ParsedQuery, category: str | None, more: bool) -> list[Product]:
        by_name = not parsed.product_types and bool(parsed.terms)  # no product type we know: match on the name
        usual = OTHER_CANDIDATES if by_name else MAX_CANDIDATES
        urls = self.discover(query, parsed, category, max_candidates=MORE_CANDIDATES if more else usual)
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
            if by_name:
                name = f"{product.brand} {product.name}"
                head = f"{product.brand} {main_part(re.split(r' (?:with|for) ', product.name, flags=re.I)[0])}"
                if not names_product(parsed.terms, head, name) or is_accessory_for(parsed.terms, head, name):
                    return None
            return product

        with ThreadPoolExecutor(max_workers=min(12, len(urls))) as pool:
            fetched = [p for p in pool.map(fetch_one, urls) if p is not None]

        if by_name and any((p.category, p.product_type) == OTHER for p in fetched):
            # "coffee" should show coffee, not coffee soap; a brand's own products ("mamaearth") still count.
            words = set(parsed.terms.split())
            fetched = [
                p for p in fetched
                if (p.category, p.product_type) == OTHER or words & set(normalize(p.brand).split())
            ]
        return _merge_same_products(fetched)
