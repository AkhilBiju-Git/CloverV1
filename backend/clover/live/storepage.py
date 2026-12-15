"""Reads a store's product page: price, MRP, stock and rating, plus name, brand, description and size.

Used by scripts/refresh_snapshot.py and by the live link check. Pages are fetched with an honest user agent.
Stores that refuse that (Myntra) raise FetchError; we don't work around blocks.
"""

import html as html_lib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import parse_qs, urljoin, urlparse

import httpx2

USER_AGENT = "CloverBot/0.1 (hackathon price checker)"
MAX_REDIRECTS = 5
_LD_BLOCK = re.compile(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", re.S | re.I)
_OG_IMAGE = re.compile(
    r'<meta[^>]+(?:property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']|'
    r'content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\'])',
    re.I,
)
_TAG = re.compile(r"<[^>]+>")
_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*(ml|l|ltr|litre|liter|g|gm|kg)\b", re.I)
_UNITS = {"ml": "ml", "l": "l", "ltr": "l", "litre": "l", "liter": "l", "g": "g", "gm": "g", "kg": "kg"}


class FetchError(Exception):
    pass


@dataclass(frozen=True)
class Page:
    url: str  # where we ended up after redirects
    html: str


@dataclass(frozen=True)
class PageOffer:
    """What a product page says right now. None means the page didn't say."""

    price: float | None = None
    mrp: float | None = None
    in_stock: bool | None = None
    rating: float | None = None
    review_count: int | None = None


@dataclass(frozen=True)
class PageDetails:
    name: str
    brand: str | None = None
    description: str = ""
    image_url: str | None = None
    size: tuple[float, str] | None = None  # (value, unit), e.g. (600, "ml")


def fetch_page(
    url: str, allowed: Callable[[str], bool] | None = None, timeout: float = 20, client: httpx2.Client | None = None
) -> Page:
    """Fetch a page, following redirects ourselves so every hop can be checked with `allowed`.
    Links typed by users must only ever reach store sites, never internal or arbitrary addresses."""
    own = client is None
    client = client or httpx2.Client(headers={"User-Agent": USER_AGENT, "Accept": "text/html"}, timeout=timeout)
    try:
        for _ in range(MAX_REDIRECTS + 1):
            if allowed and not allowed(url):
                raise FetchError(f"not a store we can check: {urlparse(url).hostname}")
            try:
                response = client.get(url)
            except httpx2.HTTPError as e:
                raise FetchError(f"{type(e).__name__}: {e}") from e
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    raise FetchError("redirect without location")
                url = urljoin(url, location)
                continue
            if response.status_code >= 400:
                raise FetchError(f"HTTP {response.status_code}")
            return Page(url=url, html=response.text)
        raise FetchError("too many redirects")
    finally:
        if own:
            client.close()


def read_offer(html: str, url: str) -> PageOffer:
    """Nykaa's page state when present (it has every size), else the page's JSON-LD product block."""
    state = _nykaa_product(html)
    if state is not None:
        chosen = _nykaa_variant(state, url)
        if chosen is None:
            return PageOffer()  # that size is gone; better to report nothing than another size's price
        return PageOffer(
            price=_number(chosen.get("offerPrice")),
            mrp=_number(chosen.get("mrp")),
            in_stock=chosen.get("inStock"),
            rating=_number(state.get("rating")),
            review_count=_whole(state.get("ratingCount")),
        )
    item, offers = _json_ld_product(html)
    if offers:
        stock = [s for s in (_in_stock(o.get("availability")) for o in offers) if s is not None]
        rating = item.get("aggregateRating") or {}
        return PageOffer(
            price=_number(offers[0].get("price") or offers[0].get("lowPrice")),
            in_stock=any(stock) if stock else None,  # a product with sizes is in stock if any size is
            rating=_number(rating.get("ratingValue")),
            review_count=_whole(rating.get("ratingCount") or rating.get("reviewCount")),
        )
    if _is_amazon(url, html):
        return _amazon_offer(html)
    return PageOffer()


def read_details(html: str, url: str) -> PageDetails | None:
    """Name, brand, description, image and size, or None when the page has no product."""
    state = _nykaa_product(html)
    if state is not None and state.get("name"):
        chosen = _nykaa_variant(state, url) or {}
        return PageDetails(
            name=_text(state["name"]),
            brand=state.get("brandName") or None,
            description=_text(state.get("description") or ""),
            image_url=state.get("imageUrl") or None,
            size=_size(chosen.get("packSize") or "") or _size(state["name"]),
        )
    item, _ = _json_ld_product(html)
    if _is_amazon(url, html):
        amz = _amazon_details(html, item, url)
        if amz is not None:
            return amz
    if not item.get("name"):
        return None
    brand = item.get("brand")
    return PageDetails(
        name=_text(item["name"]),
        brand=(brand.get("name") if isinstance(brand, dict) else brand) or None,
        description=_text(item.get("description") or ""),
        image_url=_image_url(item.get("image"), html, url),
        size=_size(item["name"]),
    )


def _is_amazon(url: str, html: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return "amazon." in host or "amzn." in host or 'id="productTitle"' in html


def _amazon_details(html: str, ld_item: dict, url: str) -> PageDetails | None:
    pt = re.search(r'<span[^>]+id="productTitle"[^>]*>(.*?)</span>', html, re.S)
    name = _text(pt.group(1)) if pt else _text(ld_item.get("name") or "")
    if not name:
        return None
    by = re.search(r'<a[^>]+id="bylineInfo"[^>]*>(.*?)</a>', html, re.S)
    brand_raw = _text(by.group(1)) if by else ""
    brand = re.sub(r"^(?:Visit the |Brand:\s*)", "", brand_raw, flags=re.I)
    brand = re.sub(r"\s+Store$", "", brand, flags=re.I).strip() or None
    if not brand:
        ld_brand = ld_item.get("brand")
        brand = (ld_brand.get("name") if isinstance(ld_brand, dict) else ld_brand) or None
    fb = re.search(r'<div[^>]+id="feature-bullets"[^>]*>(.*?)</div>', html, re.S)
    desc = _text(fb.group(1)) if fb else _text(ld_item.get("description") or "")
    img = _image_url(ld_item.get("image"), html, url)
    if not img:
        li = re.search(r'id="landingImage"[^>]+(?:data-old-hires|src)=["\']([^"\']+)["\']', html)
        if li and li.group(1).startswith(("http://", "https://")):
            img = li.group(1)
    return PageDetails(name=name, brand=brand, description=desc, image_url=img, size=_size(name))


def _amazon_price(html: str) -> float | None:
    """The product's own price. Amazon often leaves the main price block empty for us while the page is full of other
    products' prices, so only blocks about this product count: the main price, "This item", then "New from"."""
    blocks = [html[m.end():].split("data-feature-name=", 1)[0] for m in re.finditer(r'id="corePrice[^"]*"[^>]*>', html)]
    if m := re.search(r'This item:\s*</span>(.*?)id="ProductTitle-2"', html, re.S):
        blocks.append(m.group(1))
    if m := re.search(r'<a[^>]+id="aod-ingress-link"[^>]*>(.*?)</a>', html, re.S):
        blocks.append(m.group(1))
    for block in blocks:
        m = re.search(r'class="a-offscreen"[^>]*>[^0-9<]*([\d,]+(?:\.\d+)?)', block) or re.search(
            r'class="a-price-whole"[^>]*>([\d,]+)', block
        )
        if m and (price := _number(m.group(1))):
            return price
    return None


def _amazon_in_stock(html: str) -> bool | None:
    avail = re.search(r'id="availability"[^>]*>(.*?)</div>', html, re.S)
    text = _text(avail.group(1)).lower() if avail else ""
    if "unavailable" in text or "out of stock" in text or 'id="outOfStock"' in html:
        return False
    return True if "in stock" in text or 'id="add-to-cart-button"' in html else None


def _amazon_offer(html: str) -> PageOffer:
    price = _amazon_price(html)
    if not price:
        return PageOffer()
    rat = re.search(r'id="acrPopover"[^>]*title="([\d.]+)\s+out of\s+5', html)
    rev = re.search(r'id="acrCustomerReviewText"[^>]*>\s*\(?([\d,]+)', html)
    return PageOffer(
        price=price,
        in_stock=_amazon_in_stock(html),
        rating=_number(rat.group(1)) if rat else None,
        review_count=_whole(rev.group(1)) if rev else None,
    )


def _image_url(image, html: str, page_url: str) -> str | None:
    raw = image[0] if isinstance(image, list) and image else image if isinstance(image, str) else None
    if raw and raw.startswith(("http://", "https://")):
        return raw
    if m := _OG_IMAGE.search(html):
        og = (m.group(1) or m.group(2) or "").strip()
        if og.startswith(("http://", "https://", "//")):
            return urljoin(page_url, og)
    return urljoin(page_url, raw) if raw else None


def _nykaa_product(html: str) -> dict | None:
    start = html.find("__PRELOADED_STATE__")
    if start < 0:
        return None
    try:
        state, _ = json.JSONDecoder().raw_decode(html, html.index("{", start))
        product = state["productPage"]["product"]
    except (ValueError, KeyError, TypeError):
        return None
    return product if isinstance(product, dict) else None


def _nykaa_variant(product: dict, url: str) -> dict | None:
    """The top of Nykaa's state is the default size; a ?skuId= link means one size from the variants list."""
    sku = parse_qs(urlparse(url).query).get("skuId", [None])[0]
    if not sku:
        return product
    return next((v for v in product.get("variants") or [] if str(v.get("childId")) == sku), None)


def _json_ld_product(html: str) -> tuple[dict, list[dict]]:
    """The first Product/ProductGroup in the page's JSON-LD, and all its offers (one per size for groups)."""
    for block in _LD_BLOCK.findall(html):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for item in _items(data):
            types = item.get("@type")
            if not {"Product", "ProductGroup"} & set(types if isinstance(types, list) else [types]):
                continue
            variants = [v for v in item.get("hasVariant") or [] if isinstance(v, dict)]
            offers = [o for v in [item, *variants] for o in _list(v.get("offers")) if isinstance(o, dict)]
            return item, offers
    return {}, []


def _items(data) -> list[dict]:
    items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
    return [i for i in items if isinstance(i, dict)]


def _list(value) -> list:
    return value if isinstance(value, list) else [value] if value else []


def _in_stock(availability) -> bool | None:
    if not availability:
        return None
    return str(availability).rsplit("/", 1)[-1] in ("InStock", "LimitedAvailability", "OnlineOnly")


def _text(value: str) -> str:
    """Plain text from a field that may hold HTML."""
    return re.sub(r"\s+", " ", html_lib.unescape(_TAG.sub(" ", str(value)))).strip()


def _size(text: str) -> tuple[float, str] | None:
    m = _SIZE.search(text)
    return (float(m.group(1)), _UNITS[m.group(2).lower()]) if m else None


def _number(value) -> float | None:
    try:
        n = float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return int(n) if n.is_integer() else n


def _whole(value) -> int | None:
    n = _number(value)
    return int(n) if n is not None else None
