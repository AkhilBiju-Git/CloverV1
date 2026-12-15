from factories import eyeliners, make_product

from clover.models import Listing, RatingSummary, Weights
from clover.rank import rank, rating_score, rating_summary

PRICE_ONLY = Weights(price=100, rating=0, eco=0)


def test_default_weights_prefer_certified_product(catalog_of):
    products = eyeliners()
    results = rank(list(products), catalog_of(*products), Weights())
    assert results[0].id == "certified"
    assert results[0].badges == ["best_pick", "top_eco"]


def test_best_pick_is_never_flagged(catalog_of):
    products = eyeliners()
    results = rank(list(products), catalog_of(*products), PRICE_ONLY)
    assert results[0].id == "chemical-free"  # cheapest per ml wins on price alone...
    assert results[0].badges == ["lowest_price", "flagged"]  # ...but can't be the best pick
    assert "best_pick" in results[2].badges  # the certified one, even though it ranks last on price


def test_no_best_pick_when_every_result_is_flagged(catalog_of):
    vague = make_product("vague", claims=["Eco-friendly"])
    results = rank([vague], catalog_of(vague), Weights())
    assert results[0].badges == ["flagged"]


def test_best_pick_skips_out_of_stock(catalog_of):
    certified, _, plain = eyeliners()
    sold_out = certified.model_copy(update={"listings": [
        listing.model_copy(update={"in_stock": False}) for listing in certified.listings
    ]})
    results = rank([sold_out, plain], catalog_of(sold_out, plain), Weights())
    assert results[0].id == "certified"  # still ranked first...
    assert "best_pick" not in results[0].badges  # ...but can't be bought now
    assert results[1].badges == ["best_value", "lowest_price"]  # uncertified, so only "best value"


def test_best_pick_must_have_a_confirmed_certification(catalog_of):
    # The plain product wins on price and rating, but Clover only recommends a product with proven eco claims.
    products = eyeliners()
    results = rank(list(products), catalog_of(*products), PRICE_ONLY)
    best = [r.id for r in results if "best_pick" in r.badges]
    assert best == ["certified"]
    assert not any("best_value" in r.badges for r in results)


def test_best_pick_needs_a_green_eco_score(catalog_of):
    # Certified, but unproven claims pull its Eco Score down to the 40s: Clover won't call that its best pick.
    weak = make_product(
        "weak", price=200, claims=["Certified organic", "Biodegradable"],
        certifications=[{"id": "leaping_bunny", "verified": True}],
    )
    _, _, plain = eyeliners()
    results = rank([weak, plain], catalog_of(weak, plain), Weights())
    assert weak.id in [r.id for r in results]
    assert next(r for r in results if r.id == "weak").eco.score < 70
    assert not any("best_pick" in r.badges for r in results)
    assert any("best_value" in r.badges for r in results)


def test_best_value_when_nothing_is_certified(catalog_of):
    _, _, plain = eyeliners()
    other = make_product("other", price=900)
    results = rank([plain, other], catalog_of(plain, other), Weights())
    assert "best_value" in results[0].badges
    assert not any("best_pick" in r.badges for r in results)


def test_brand_site_listing_is_named_after_the_brand(catalog_of):
    own = make_product("own", store="brand_site", brand="Juicy Chemistry")
    catalog = catalog_of(own)
    assert rank([own], catalog, Weights())[0].best_offer.store_name == "Juicy Chemistry"
    assert catalog.store_names([own]) == ["Juicy Chemistry"]
    assert catalog.store_names([]) == []  # no results: name no stores


def test_brand_site_without_a_brand_is_named_after_its_website(catalog_of):
    own = make_product(
        "own", brand="",
        listings=[{"store": "brand_site", "url": "https://www.juicychemistry.com/products/shampoo", "price": 400}],
    )
    catalog = catalog_of(own)
    assert rank([own], catalog, Weights())[0].best_offer.store_name == "juicychemistry.com"
    assert catalog.store_names([own]) == ["juicychemistry.com"]


def test_eco_weight_reorders_results(catalog_of):
    products = eyeliners()
    results = rank(list(products), catalog_of(*products), Weights(price=0, rating=0, eco=100))
    assert [r.id for r in results] == ["certified", "plain", "chemical-free"]


def test_price_per_unit_when_sizes_are_comparable(catalog_of):
    small = make_product("small", price=400, quantity={"value": 4, "unit": "ml"})
    big = make_product("big", price=600, quantity={"value": 10, "unit": "ml"})
    results = rank([small, big], catalog_of(small, big), PRICE_ONLY)
    assert results[0].id == "big"
    assert results[0].best_offer.unit_label == "per 100 ml"
    assert results[1].scores.price == 85  # ₹10,000 vs ₹6,000 per 100 ml is 1.67x: 100 - 20 * log2(1.67)


def test_sticker_price_when_units_differ(catalog_of):
    liquid = make_product("liquid", price=400, quantity={"value": 4, "unit": "ml"})
    pencil = make_product("pencil", price=300, quantity={"value": 0.35, "unit": "g"})
    results = rank([liquid, pencil], catalog_of(liquid, pencil), PRICE_ONLY)
    assert [r.id for r in results] == ["pencil", "liquid"]
    assert results[1].scores.price == 92  # ₹400 vs ₹300


def test_price_score_loses_20_points_per_doubling(catalog_of):
    products = [make_product(str(price), price=price) for price in (100, 200, 400, 6400)]
    results = rank(products, catalog_of(*products), PRICE_ONLY)
    assert [r.scores.price for r in results] == [100, 80, 60, 0]  # 64x pricier floors at 0


def test_best_offer_is_cheapest_in_stock(catalog_of):
    product = make_product(
        "multi",
        listings=[
            {"store": "amazon_in", "url": "https://example.com/a", "price": 300, "in_stock": False},
            {"store": "nykaa", "url": "https://example.com/n", "price": 350},
            {"store": "flipkart", "url": "https://example.com/f", "price": 370},
        ],
    )
    result = rank([product], catalog_of(product), Weights())[0]
    assert result.best_offer.store == "nykaa"


def test_rating_needs_review_volume():
    assert rating_score(RatingSummary(value=4.5, count=5000)) > rating_score(RatingSummary(value=5.0, count=2))


def test_rating_summary_weights_stores_by_reviews():
    listings = [
        Listing(store="amazon_in", url="u1", price=1, rating=5.0, review_count=10),
        Listing(store="nykaa", url="u2", price=1, rating=4.0, review_count=30),
    ]
    assert rating_summary(listings) == RatingSummary(value=4.25, count=40)


def test_no_top_eco_for_a_product_that_just_makes_no_claims(catalog_of):
    plain = make_product("plain")  # no claims: baseline score
    vague = make_product("vague", claims=["Eco-friendly"])  # unproven claim: below baseline
    results = rank([plain, vague], catalog_of(plain, vague), Weights())
    assert all("top_eco" not in r.badges for r in results)
