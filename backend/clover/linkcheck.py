"""Checks a product link: the snapshot first, else the live store page.

Shared by POST /api/check-link and the WhatsApp bot. Live results run through the same rulebook as the snapshot,
but nothing on a live page is "verified": certifications it names count half until checked in the issuer's registry.
"""

import hashlib
import re
from collections.abc import Callable
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from .cache import TTLCache
from .catalog import Catalog, canonical_url
from .live.storepage import FetchError, Page, PageDetails, fetch_page, read_details, read_offer
from .models import CertClaim, LinkCheckResponse, Listing, Product, Quantity, Weights
from .rank import in_context
from .rulebook import Rulebook, load_live_stores, normalize
from .search import OTHER, parse_query

if TYPE_CHECKING:
    from .live.websearch import LiveSearcher

# Stores whose pages we read live (dl.flipkart.com is the Flipkart app's share link).
# Myntra refuses automated requests.
LIVE_HOSTS = {
    "amazon.in": "amazon_in",
    "amzn.in": "amazon_in",
    "flipkart.com": "flipkart",
    "dl.flipkart.com": "flipkart",
    "nykaa.com": "nykaa",
    **load_live_stores().hosts,
}
CACHE_SECONDS = 6 * 60 * 60
MIN_PRICE = 5  # some stores list a placeholder price of ₹1

NOT_SUPPORTED = "We can check Amazon.in, Flipkart, Nykaa and supported eco brand links for now, plus every product in our snapshot."
UNREACHABLE = "We couldn't open that page just now. Please try again in a minute."
NO_PRODUCT = "We couldn't find a product on that page."
LIVE_NOTE = (
    "Read from the store page just now. We haven't checked its claims or certifications with the issuers yet, "
    "so its Eco Score is provisional."
)
_UNIT_FAMILY = {"ml": "volume", "l": "volume", "g": "weight", "kg": "weight", "pcs": "count"}


def live_store(url: str) -> str | None:
    """The store id for a link we may fetch, or None. Only exact store hosts on the default port qualify."""
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.port:
        return None
    return LIVE_HOSTS.get(parts.hostname.lower().removeprefix("www."))


class LinkChecker:
    def __init__(
        self,
        catalog: Catalog,
        fetch: Callable[..., Page] = fetch_page,
        *,
        live: "LiveSearcher | None" = None,
        cache: TTLCache | None = None,
    ):
        self.catalog = catalog
        self.fetch = fetch
        self.live = live  # when set, a live product is also looked up on other stores
        self._cache = cache or TTLCache()

    def check(self, url: str, weights: Weights) -> LinkCheckResponse:
        url = url.strip()
        product, message = self.catalog.find_by_url(url), None
        if product is None:
            product, message = self._live(url)
        if product is None:
            return LinkCheckResponse(
                found=False, source=None, message=message, product=None, alternatives=[], weights=weights,
                dataset=self.catalog.dataset,
            )
        live = product.id not in self.catalog.products
        result, alternatives = in_context(self.catalog, product, weights, self._live_peers(product) if live else [])
        return LinkCheckResponse(
            found=True, source="live" if live else "snapshot", message=LIVE_NOTE if live else None,
            product=result, alternatives=alternatives, weights=weights, dataset=self.catalog.dataset,
        )

    def _live_peers(self, product: Product) -> list[Product]:
        """Same-type products from a live search, so a pasted link gets alternatives even when the snapshot has none.
        Searched exactly as the site searches the type's name, so a warmed or earlier search is reused."""
        if self.live is None or (product.category, product.product_type) == OTHER or len(self.catalog.peers(product)) >= 3:
            return []
        phrase = product.product_type.replace("_", " ")
        kind = (product.category, product.product_type)
        found = self.live.search(phrase, parse_query(phrase, self.catalog.rulebook))
        return [p for p in found if (p.category, p.product_type) == kind]

    def _live(self, url: str) -> tuple[Product | None, str | None]:
        key = "link2:" + url
        hit = self._cache.get(key)
        if hit is not None:
            return Product.model_validate(hit), None
        product, message = self._read(url)
        if product is not None and product.id not in self.catalog.products:
            if self.live is not None:
                product.listings.extend(self.live.other_listings(product))
            # don't remember failures: they are often a passing network problem
            self._cache.set(key, product.model_dump(mode="json"), CACHE_SECONDS)
        return product, message

    def _read(self, url: str) -> tuple[Product | None, str | None]:
        if live_store(url) is None:
            return None, NOT_SUPPORTED
        try:
            page = self.fetch(url, allowed=lambda u: live_store(u) is not None, timeout=10)
        except FetchError:
            return None, UNREACHABLE
        known = self.catalog.find_by_url(page.url)  # a share link that leads to a snapshot product
        if known is not None:
            return known, None
        return build_live_product(page, self.catalog, fallback_store=live_store(url))


def match_peer_quantity(
    details: PageDetails, catalog: Catalog, category: str, product_type: str
) -> Quantity | None:
    """The pack size, kept only when it measures the same thing as similar products (ml vs ml, not ml vs pcs)."""
    if details.size is None:
        return None
    value, unit = details.size
    peer_units = {
        _UNIT_FAMILY[p.quantity.unit] for p in catalog.products.values()
        if p.category == category and p.product_type == product_type and p.quantity
    }
    return Quantity(value=value, unit=unit) if peer_units == {_UNIT_FAMILY[unit]} else None


# Store titles put the product first and pad the rest ("Refrigerator with Digital Inverter | 5 Star"), so the type is
# read from the first part only: "Laptop Backpack with Bottle Holder" is not a water bottle.
_TITLE_BREAK = re.compile(r"\s+(?:with|for)\s+|\s*[|,(\[]\s*|\s+[-\u2013\u2014]\s+", re.IGNORECASE)
# A type word followed by one of these names something for that product, not the product ("Refrigerator Storage Box").
_ACCESSORY_WORDS = frozenset(
    "storage container crisper organizer organiser shelf stand cover holder rack tray basket bottle bag backpack "
    "case pouch mat sharpener regulator remote stabilizer stabiliser trolley".split()
)


def main_part(name: str) -> str:
    parts = [p for p in _TITLE_BREAK.split(name) if p and p.strip()]
    head = parts[0] if parts else name
    for extra in parts[1:]:  # "Godrej, 380 L Refrigerator": a brand alone is not the product
        if len(head.split()) >= 3:
            break
        head = f"{head} {extra}"
    return head


# For products we have no type for: "Laptop Sleeve", "iPhone 15 Back Cover", "Coffee Mug".
_EXTRA_ACCESSORY_WORDS = _ACCESSORY_WORDS | frozenset(
    "mug cup sleeve skin sticker charger cable adapter adaptor protector guard glass strap battery table filter "
    "maker machine grinder cleaner spray lace laces insole insoles toy keychain poster".split()
)


_CARRIERS = frozenset("desk stand table holder bag backpack case cover sleeve rack".split())


def is_accessory_for(terms: str, head: str, name: str) -> bool:
    """Whether a title names something for the searched product rather than the product itself."""
    words = re.findall(r"\w+", normalize(head))
    wanted = terms.split()
    all_words = re.findall(r"\w+", normalize(name))
    # "Adjustable Desk for Laptop"; "Swiss Military 15.6 Laptop with USB Port Backpack (Black, 25 L)"
    if (_CARRIERS - set(wanted)).intersection([*words, *all_words[-1:]]) or (
        {"backpack", "mug", "mugs", "candle", "candles"} - set(wanted)
    ).intersection(all_words):
        return True
    at = max((i for i, w in enumerate(words) if w.rstrip("s") == wanted[-1].rstrip("s")), default=None)
    if at is None:
        return False
    # "for"/"with" already ended the main part, so whatever follows the searched word is the real product.
    return bool((_EXTRA_ACCESSORY_WORDS - set(wanted)).intersection(words[at + 1:]))


def _is_accessory(head: str, rb: Rulebook, category: str, product_type: str) -> bool:
    text = normalize(head)
    for pattern in rb.categories[category].product_types[product_type]:
        for m in pattern.finditer(text):
            if _ACCESSORY_WORDS.intersection(text[m.end():].split()[:2]):
                return True
    return False


def build_live_product(
    page: Page,
    catalog: Catalog,
    *,
    fallback_store: str | None = None,
    category_filter: str | None = None,
    allowed_types: tuple[tuple[str, str], ...] = (),
) -> tuple[Product | None, str | None]:
    """Parse a fetched store page into a Product, or return (None, reason)."""
    details, offer = read_details(page.html, page.url), read_offer(page.html, page.url)
    if details is None or not offer.price or offer.price < MIN_PRICE:
        return None, NO_PRODUCT
    rb = catalog.rulebook
    head = main_part(details.name)
    types = parse_query(head, rb, category_filter).product_types
    if not types and (not allowed_types or OTHER in allowed_types):
        category, product_type = OTHER
    elif allowed_types:
        matching = [t for t in types if t in allowed_types]
        if not matching:
            return None, f'"{details.name}" is a different product type.'
        category, product_type = matching[0]
    else:
        category, product_type = types[0]
    if types and _is_accessory(head, rb, category, product_type):
        return None, f'"{details.name}" looks like an accessory, not a {product_type.replace("_", " ")} we compare.'
    store = live_store(page.url) or fallback_store
    if store is None:
        return None, NOT_SUPPORTED
    return Product(
        id="live-" + hashlib.sha1(canonical_url(page.url).encode()).hexdigest()[:12],
        name=details.name,
        brand=details.brand or "Unknown brand",
        category=category,
        product_type=product_type,
        quantity=match_peer_quantity(details, catalog, category, product_type),
        image_url=details.image_url,
        claims=claim_excerpts(details, rb.match_claim),
        certifications=[
            CertClaim(id=c.id, verified=False, evidence="Named on the store page; not checked in the issuer's registry")
            for c in rb.match_certifications(f"{details.name}. {details.description}", category)
        ],
        listings=[Listing(
            store=store,
            url=page.url,
            price=offer.price,
            mrp=offer.mrp or None,
            rating=offer.rating,
            review_count=offer.review_count or 0,
            in_stock=offer.in_stock is not False,
        )],
        live=True,
    ), None


def claim_excerpts(details: PageDetails, match: Callable[[str], list]) -> list[str]:
    """Short excerpts holding a claim the rulebook knows: the title, then description sentences and phrases."""
    parts = [details.name, *re.split(r"(?<=[.!?])\s+|\s*[•|;\n]\s*", details.description)]
    out: list[str] = []
    for part in parts:
        pieces = [part] if len(part) <= 200 else part.split(",")  # long sentences: look at each phrase
        for piece in (p.strip() for p in pieces):
            if piece and len(piece) <= 200 and piece not in out and match(piece):
                out.append(piece)
    return out[:8]
