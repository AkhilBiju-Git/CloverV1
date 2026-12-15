"""Ranks products by a weighted blend of price, rating and Eco Score, and assigns badges."""

import math
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from .audit import audit
from .models import Listing, Offer, Product, ProductResult, Quantity, RatingSummary, Scores, Weights

if TYPE_CHECKING:
    from .catalog import Catalog

# A product with few reviews is pulled toward this rating, as if it had PRIOR_REVIEWS extra reviews.
PRIOR_RATING = 3.5
PRIOR_REVIEWS = 25

FLAGGED_VERDICTS = ("misleading", "unverified_claims")
VERIFIED_VERDICTS = ("verified", "partly_verified")
# "Best pick" also needs a green Eco Score (the band the site colours green), so a certified product that loses
# most of its points to unproven claims isn't recommended over greener ones.
BEST_PICK_MIN_ECO = 70

# Price score drops this many points each time the price doubles over the cheapest (32x pricier scores 0).
# A log scale keeps one very cheap outlier from flattening every other score to near zero.
PRICE_POINTS_PER_DOUBLING = 20

_UNITS = {"ml": (1, "ml"), "l": (1000, "ml"), "g": (1, "g"), "kg": (1000, "g"), "pcs": (1, "piece")}


def unit_price(price: float, quantity: Quantity | None) -> tuple[float, str] | None:
    """Price per 100 ml / 100 g / piece, with its label."""
    if quantity is None:
        return None
    factor, base = _UNITS[quantity.unit]
    amount = quantity.value * factor
    if base == "piece":
        return price / amount, "per piece"
    return price / amount * 100, f"per 100 {base}"


def rating_summary(listings: list[Listing]) -> RatingSummary:
    """Combine store ratings, weighting each store by its number of reviews."""
    rated = [l for l in listings if l.rating is not None]
    if not rated:
        return RatingSummary(value=None, count=0)
    count = sum(l.review_count for l in rated)
    if count:
        value = sum(l.rating * l.review_count for l in rated) / count
    else:
        value = sum(l.rating for l in rated) / len(rated)
    return RatingSummary(value=round(value, 2), count=count)


def rating_score(summary: RatingSummary) -> float:
    """0-100. Few reviews -> pulled toward PRIOR_RATING, so 5.0 from 2 reviews doesn't beat 4.5 from 5,000."""
    mean = summary.value if summary.value is not None else PRIOR_RATING
    adjusted = (mean * summary.count + PRIOR_RATING * PRIOR_REVIEWS) / (summary.count + PRIOR_REVIEWS)
    return max(0.0, min(100.0, (adjusted - 1) / 4 * 100))


# Listings on a brand's own website use this store id; they're shown under the brand's name, not "Brand store".
BRAND_SITE = "brand_site"


def brand_site_name(brand: str | None, url: str) -> str:
    """A brand's own shop is named after the brand, or after its website when the brand isn't known."""
    if brand:
        return brand
    host = urlparse(url).hostname or ""
    return host.removeprefix("www.") or "Brand website"


def store_display_name(store: str, brand: str, store_names: dict[str, str], url: str = "") -> str:
    if store == BRAND_SITE:
        return brand_site_name(brand, url)
    return store_names.get(store, store)


def _offer(listing: Listing, product: Product, store_names: dict[str, str]) -> Offer:
    quantity = product.quantity
    per_unit = unit_price(listing.price, quantity)
    discount = None
    if listing.mrp and listing.mrp > listing.price:
        discount = round((listing.mrp - listing.price) / listing.mrp * 100)
    return Offer(
        store=listing.store,
        store_name=store_display_name(listing.store, product.brand, store_names, listing.url),
        url=listing.url,
        price=listing.price,
        mrp=listing.mrp,
        discount_pct=discount,
        unit_price=round(per_unit[0], 2) if per_unit else None,
        unit_label=per_unit[1] if per_unit else None,
        rating=listing.rating,
        review_count=listing.review_count,
        in_stock=listing.in_stock,
    )


def rank(products: list[Product], catalog: "Catalog", weights: Weights) -> list[ProductResult]:
    if not products:
        return []

    store_names = {**catalog.rulebook.stores, **catalog.rulebook.live_store_names}
    rows = []
    for p in products:
        # In-stock offers first, then cheapest; the first offer is the best offer.
        offers = sorted(
            (_offer(l, p, store_names) for l in p.listings),
            key=lambda o: (not o.in_stock, o.price),
        )
        rows.append((p, offers, rating_summary(p.listings)))

    # Compare price per unit only when every product uses the same unit; otherwise compare sticker price.
    labels = {offers[0].unit_label for _, offers, _ in rows}
    use_unit = len(labels) == 1 and None not in labels
    basis = [offers[0].unit_price if use_unit else offers[0].price for _, offers, _ in rows]
    cheapest = min(basis)
    total_weight = weights.price + weights.rating + weights.eco

    scored = []
    for (p, offers, rating), b in zip(rows, basis):
        eco = catalog.eco.get(p.id) or audit(p, catalog.rulebook)  # live products aren't pre-scored
        price_s = max(0.0, 100 - PRICE_POINTS_PER_DOUBLING * math.log2(b / cheapest))
        rating_s = rating_score(rating)
        overall = (weights.price * price_s + weights.rating * rating_s + weights.eco * eco.score) / total_weight
        result = ProductResult(
            id=p.id,
            name=p.name,
            brand=p.brand,
            category=p.category,
            product_type=p.product_type,
            quantity=p.quantity,
            image_url=p.image_url,
            best_offer=offers[0],
            offers=offers,
            rating=rating,
            eco=eco,
            scores=Scores(price=round(price_s), rating=round(rating_s), eco=eco.score, overall=round(overall)),
            badges=[],
            live=p.live,
        )
        scored.append((overall, b, result))

    scored.sort(key=lambda t: (-t[0], t[1]))
    results = [r for _, _, r in scored]

    # "Best pick" is Clover's recommendation, so it must be green: a certification confirmed with its issuer,
    # a green Eco Score, and buyable now. When no product qualifies, the best unflagged buyable product is only
    # "Best value".
    best_pick = next(
        (
            r for r in results
            if r.eco.verdict in VERIFIED_VERDICTS and r.eco.score >= BEST_PICK_MIN_ECO and r.best_offer.in_stock
        ),
        None,
    )
    best_value = None if best_pick else next(
        (r for r in results if r.eco.verdict not in FLAGGED_VERDICTS and r.best_offer.in_stock), None
    )
    lowest = min(scored, key=lambda t: t[1])[2]
    # "Top Eco" needs a certification we confirmed in the issuer's registry. Not a product that merely makes no
    # claims, and not a live page that only names a certification we haven't checked yet.
    proven = [r for r in results if r.eco.verdict in VERIFIED_VERDICTS]
    top_eco = max(proven, key=lambda r: r.eco.score, default=None)

    for r in results:
        if r is best_pick:
            r.badges.append("best_pick")
        if r is best_value:
            r.badges.append("best_value")
        if len(results) > 1 and r is lowest:
            r.badges.append("lowest_price")
        if r is top_eco and len(results) > 1:
            r.badges.append("top_eco")
        if r.eco.verdict in FLAGGED_VERDICTS:
            r.badges.append("flagged")
    return results


def in_context(
    catalog: "Catalog", product: Product, weights: Weights, extra: list[Product] = ()
) -> tuple[ProductResult, list[ProductResult]]:
    """Score a product against others of the same type (plus `extra`, e.g. live finds); return it and the top 3."""
    peers = catalog.peers(product) + [p for p in extra if p.id != product.id]
    if product.id not in catalog.products:  # a live product, read from a store page just now
        peers.append(product)
    ranked = rank(peers, catalog, weights)
    result = next(r for r in ranked if r.id == product.id)
    return result, [r for r in ranked if r.id != product.id][:3]
