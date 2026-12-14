"""TinyFish Search and Fetch (free tier): find marketplace product pages without scraping their search pages,
and read a product page when the store blocks our direct request. Docs: https://docs.tinyfish.ai"""

import os
import re
from collections.abc import Callable

import httpx2

from .storepage import FetchError, Page, fetch_page

SEARCH_URL = "https://api.search.tinyfish.ai"
FETCH_URL = "https://api.fetch.tinyfish.ai"
SEARCH_TIMEOUT = 8.0
FETCH_TIMEOUT_MS = 15_000
FETCH_CACHE_SECONDS = 6 * 60 * 60  # TinyFish may answer from its own cache if the copy is younger than this

MARKETPLACE_DOMAINS = ("amazon.in", "flipkart.com", "nykaa.com")
_PRODUCT_LINKS = {
    "amazon.in": re.compile(r"^https://(?:www\.)?amazon\.in/(?:[^?#]*/)?dp/([A-Z0-9]{10})"),
    "flipkart.com": re.compile(r"^https://(?:www\.)?flipkart\.com/[^?#]+/p/itm[0-9a-zA-Z]+"),
    "nykaa.com": re.compile(r"^https://(?:www\.)?nykaa\.com/[^?#]+/p/\d+"),
}


def api_key() -> str:
    return os.environ.get("TINYFISH_API_KEY", "").strip()


def _product_url(url: str) -> tuple[str, str] | None:
    """(domain, clean product URL) for a marketplace product page link, else None."""
    for domain, pattern in _PRODUCT_LINKS.items():
        m = pattern.match(url)
        if m:
            if domain == "amazon.in":
                return domain, f"https://www.amazon.in/dp/{m.group(1)}"
            return domain, m.group(0)
    return None


def search_marketplaces(query: str, key: str, *, pages: int = 1) -> list[list[str]] | None:
    """Product URLs grouped by marketplace, or None when TinyFish is unavailable (caller falls back to scraping)."""
    groups: dict[str, list[str]] = {d: [] for d in MARKETPLACE_DOMAINS}
    with httpx2.Client(timeout=SEARCH_TIMEOUT, headers={"X-API-Key": key}) as client:
        for page in range(pages):
            try:
                r = client.get(
                    SEARCH_URL,
                    params={
                        "query": f"{query} buy online",
                        "location": "IN",
                        "language": "en",
                        "include_domains": ",".join(MARKETPLACE_DOMAINS),
                        "page": page,
                    },
                )
                if r.status_code >= 400:
                    return None if page == 0 else list(groups.values())
                results = r.json().get("results") or []
            except (httpx2.HTTPError, ValueError, AttributeError):
                return None if page == 0 else list(groups.values())
            for item in results:
                found = _product_url(str(item.get("url") or ""))
                if found and found[1] not in groups[found[0]]:
                    groups[found[0]].append(found[1])
    return list(groups.values())


def fetch_via_tinyfish(url: str, key: str, timeout: float) -> Page:
    """Read one page through TinyFish Fetch as HTML (it renders JavaScript pages when needed)."""
    try:
        r = httpx2.post(
            FETCH_URL,
            headers={"X-API-Key": key},
            json={
                "urls": [url],
                "format": "html",
                "ttl": FETCH_CACHE_SECONDS,
                "per_url_timeout_ms": int(min(timeout * 1000, FETCH_TIMEOUT_MS)),
            },
            timeout=timeout + 5,
        )
        data = r.json() if r.status_code < 400 else {}
    except (httpx2.HTTPError, ValueError) as e:
        raise FetchError(f"TinyFish: {type(e).__name__}") from e
    for item in data.get("results") or []:
        if isinstance(item.get("text"), str) and item["text"]:
            return Page(url=item.get("final_url") or url, html=item["text"])
    errors = data.get("errors") or [{}]
    raise FetchError(f"TinyFish: {errors[0].get('error') or f'HTTP {r.status_code}'}")


def with_tinyfish_fallback(key: str, fetch: Callable[..., Page] = fetch_page) -> Callable[..., Page]:
    """A fetch_page that retries blocked marketplace pages through TinyFish. Other stores are fetched directly only."""

    def fetch_with_fallback(url: str, allowed: Callable[[str], bool] | None = None, timeout: float = 20, **kw) -> Page:
        try:
            return fetch(url, allowed=allowed, timeout=timeout, **kw)
        except FetchError:
            if _product_url(url) is None or (allowed and not allowed(url)):
                raise
        page = fetch_via_tinyfish(url, key, max(timeout, 12.0))
        if allowed and not allowed(page.url):
            raise FetchError("TinyFish redirected outside the store")
        return page

    return fetch_with_fallback
