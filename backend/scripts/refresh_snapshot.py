"""Re-read price, MRP, stock and rating for every snapshot listing from the live store page.

    uv run python scripts/refresh_snapshot.py            # show what changed
    uv run python scripts/refresh_snapshot.py --write    # also save it to the snapshot files

Only listing lines are rewritten, so the files keep their hand-written layout. Myntra refuses automated
requests, so its listings are skipped. Check big price jumps by hand: they can mean the link now opens
another size.
"""

import argparse
import json
import re
import sys
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from clover.catalog import SNAPSHOT_DIR  # noqa: E402
from clover.live.storepage import FetchError, PageOffer, fetch_page, read_offer  # noqa: E402

SKIP_STORES = {"myntra": "Myntra refuses automated requests"}
FIELDS = ("price", "mrp", "in_stock", "rating", "review_count")
DELAY_SECONDS = 1.5  # between requests, to go easy on the stores

_PRODUCT_ID = re.compile(r'^\s*"id": "([^"]+)",$')
_CAPTURED = re.compile(r'"captured_at": "[\d-]+"')


def refresh_text(text: str, read: Callable[[str], PageOffer]) -> tuple[str, list[str]]:
    """Update every listing line in one snapshot file. Returns the new text and one report line per listing."""
    lines, report, product = text.split("\n"), [], "?"
    for i, line in enumerate(lines):
        if m := _PRODUCT_ID.match(line):
            product = m.group(1)
        stripped = line.strip()
        if not stripped.startswith('{"store":'):
            continue
        comma = "," if stripped.endswith(",") else ""
        listing = json.loads(stripped.rstrip(","))
        label = f"{product} @ {listing['store']}"
        if listing["store"] in SKIP_STORES:
            report.append(f"  skip   {label}: {SKIP_STORES[listing['store']]}")
            continue
        try:
            offer = read(listing["url"])
        except FetchError as e:
            report.append(f"  FAIL   {label}: {e}")
            continue
        if offer.price is None:
            report.append(f"  FAIL   {label}: no price on the page (sold out, or the size is gone?)")
            continue
        changes = []
        for field in FIELDS:
            new = getattr(offer, field)
            old = listing.get(field, True if field == "in_stock" else None)
            if field == "rating" and new is not None:
                new = round(new, 1)
            if new is not None and new != old:
                listing[field] = new
                changes.append(f"{field} {old} -> {new}")
        if changes:
            indent = line[: len(line) - len(line.lstrip())]
            lines[i] = indent + json.dumps(listing, ensure_ascii=False) + comma
            report.append(f"  update {label}: " + ", ".join(changes))
        else:
            report.append(f"  same   {label}")
    return "\n".join(lines), report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true", help="save the changes to the snapshot files")
    parser.add_argument("files", nargs="*", help="snapshot files (default: all)")
    args = parser.parse_args()

    def read(url: str) -> PageOffer:
        time.sleep(DELAY_SECONDS)
        return read_offer(fetch_page(url).html, url)

    paths = [Path(f) for f in args.files] or sorted(SNAPSHOT_DIR.glob("*.json"))
    for path in paths:
        print(path.name)
        text = path.read_text(encoding="utf-8")
        new_text, report = refresh_text(text, read)
        print("\n".join(report))
        if args.write and new_text != text:
            new_text = _CAPTURED.sub(f'"captured_at": "{date.today().isoformat()}"', new_text, count=1)
            path.write_text(new_text, encoding="utf-8")
            print("  saved")


if __name__ == "__main__":
    main()
