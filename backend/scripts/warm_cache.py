"""Run likely judge searches against a running server: fills the live-search cache and flags weak results.

    uv run python scripts/warm_cache.py                      # default list, server at http://localhost:8000
    uv run python scripts/warm_cache.py --base http://localhost:8001 "bamboo toothbrush" "kajal under 300"

Fresh searches are spaced out so TinyFish's free Search limit (30 a minute; one fresh query uses up to 6) is not hit.
Run it within CLOVER_CACHE_HOURS of the demo so the results are still cached then.
"""

import argparse
import collections
import json
import time
import urllib.error
import urllib.parse
import urllib.request

FRESH_GAP_SECONDS = 13  # a fresh query makes up to 6 TinyFish searches; 6 every 13 s stays under 30 a minute

QUERIES = [
    # personal care
    "toothbrush", "bamboo toothbrush", "toothpaste", "shampoo", "conditioner", "face wash", "soap", "body wash",
    "hand wash", "moisturizer", "sunscreen", "deodorant", "hair oil", "sanitary pads", "menstrual cup", "diapers",
    "baby wipes",
    # makeup
    "kajal", "kajal under 300", "lipstick", "lip balm", "mascara", "eyeliner", "foundation", "nail polish",
    # home cleaning
    "laundry detergent", "dishwash liquid", "floor cleaner", "toilet cleaner",
    # kitchen
    "steel water bottle", "lunch box", "bamboo cutting board", "garbage bags", "biodegradable garbage bags",
    "reusable straws", "kitchen scrubber", "cookware",
    # clothing
    "organic cotton t shirt", "jeans", "socks", "kurta",
    # appliances
    "5 star ac", "refrigerator", "washing machine", "ceiling fan", "led bulb", "water purifier",
    # phrasing judges may try
    "eco friendly shampoo", "organic face wash under 500", "plastic free toothbrush", "natural deodorant",
]


def search(base: str, query: str) -> tuple[dict | None, float, str]:
    t = time.time()
    try:
        url = f"{base}/api/search?q={urllib.parse.quote(query)}"
        with urllib.request.urlopen(url, timeout=120) as r:
            return json.load(r), time.time() - t, ""
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        return None, time.time() - t, str(e)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("queries", nargs="*")
    args = ap.parse_args()
    weak = []
    for query in args.queries or QUERIES:
        data, took, error = search(args.base, query)
        if data is None:
            weak.append(query)
            print(f"{query!r:34} ERROR {error}")
            continue
        results = data.get("results", [])
        stores = collections.Counter(o["store"] for r in results for o in r["offers"])
        verdicts = collections.Counter(r["eco"]["verdict"] for r in results)
        live = sum(r.get("live", False) for r in results)
        flag = "  <-- weak" if len(results) < 3 else ""
        if flag:
            weak.append(query)
        print(
            f"{query!r:34} {took:5.1f}s {len(results):2} results ({live} live) "
            f"stores={dict(stores)} verdicts={dict(verdicts)}{flag}"
        )
        if data.get("message") and len(results) < 3:
            print(f"{'':34} message: {data['message']}")
        if took > 1:  # it went out to the stores, not the cache
            time.sleep(FRESH_GAP_SECONDS)
    print(f"\n{len(weak)} weak: {weak}" if weak else "\nAll queries returned 3+ results.")


if __name__ == "__main__":
    main()
