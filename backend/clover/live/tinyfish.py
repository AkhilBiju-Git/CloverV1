"""TinyFish Search (free tier) finds marketplace product pages without scraping their search pages, which block
automated requests more often than product pages do. Docs: https://docs.tinyfish.ai
(TinyFish Fetch was tried for blocked product pages, but its HTML drops the JSON-LD the store parser needs.)"""

import os
import re
from concurrent.futures import ThreadPoolExecutor

import httpx2

SEARCH_URL = "https://api.search.tinyfish.ai"
SEARCH_TIMEOUT = 8.0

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
            # Search results may drop "www."; Nykaa then answers 404 and Flipkart an empty page.
            return domain, re.sub(r"^https://(?:www\.)?", "https://www.", m.group(0))
    return None


def _search_store(client: httpx2.Client, query: str, domain: str) -> list[str] | None:
    try:
        r = client.get(SEARCH_URL, params={"query": query, "location": "IN", "language": "en", "include_domains": domain})
        if r.status_code >= 400:
            return None
        results = r.json().get("results") or []
    except (httpx2.HTTPError, ValueError, AttributeError):
        return None
    urls = (_product_url(str(item.get("url") or "")) for item in results)
    return list(dict.fromkeys(found[1] for found in urls if found))


def search_marketplaces(query: str, key: str) -> list[list[str]] | None:
    """Product URLs per marketplace, or None when TinyFish is unavailable (the caller then scrapes directly).
    One search per store: a combined search mostly returns category pages instead of products."""
    with httpx2.Client(timeout=SEARCH_TIMEOUT, headers={"X-API-Key": key}) as client:
        with ThreadPoolExecutor(max_workers=len(MARKETPLACE_DOMAINS)) as pool:
            groups = list(pool.map(lambda d: _search_store(client, query, d), MARKETPLACE_DOMAINS))
    return None if all(g is None for g in groups) else [g or [] for g in groups]
