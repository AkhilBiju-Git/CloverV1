"""Small builders for test products. Brands here are made up."""

from clover.live.storepage import FetchError
from clover.models import Product


def offline(url: str, **_) -> None:
    """A page fetcher for tests: behaves like a network that is down, so tests never reach real stores."""
    raise FetchError("offline in tests")


def make_product(
    id: str = "test-product",
    *,
    price: float = 400,
    rating: float | None = 4.2,
    reviews: int = 100,
    store: str = "amazon_in",
    **fields,
) -> Product:
    data = {
        "id": id,
        "name": f"Test {id}",
        "brand": "TestCo",
        "category": "makeup",
        "product_type": "eyeliner",
        "quantity": {"value": 4, "unit": "ml"},
        "listings": [
            {
                "store": store,
                "url": f"https://example.com/{store}/{id}",
                "price": price,
                "rating": rating,
                "review_count": reviews,
            }
        ],
    }
    data.update(fields)
    return Product.model_validate(data)


def eyeliners() -> tuple[Product, Product, Product]:
    """A certified product, a greenwashed one, and a plain one with no eco claims."""
    certified = make_product(
        "certified",
        name="Herbal Eyeliner",
        brand="Herbsy",
        claims=["Certified organic"],
        certifications=[{"id": "cosmos_organic", "verified": True}, {"id": "leaping_bunny", "verified": True}],
        listings=[
            {"store": "nykaa", "url": "https://www.nykaa.com/herbsy-eyeliner/p/123", "price": 549, "mrp": 699,
             "rating": 4.6, "review_count": 1240},
            {"store": "amazon_in", "url": "https://www.amazon.in/Herbsy-Eyeliner/dp/B0TESTAAAA", "price": 579,
             "mrp": 699, "rating": 4.5, "review_count": 610},
        ],
    )
    greenwashed = make_product(
        "chemical-free",
        name="100% Chemical-Free Liner",
        brand="PureNova",
        quantity={"value": 3.5, "unit": "ml"},
        claims=["100% chemical-free", "All natural ingredients"],
        listings=[
            {"store": "flipkart", "url": "https://www.flipkart.com/purenova-liner/p/itmabc123?pid=X", "price": 299,
             "mrp": 499, "rating": 3.4, "review_count": 210},
            {"store": "amazon_in", "url": "https://www.amazon.in/dp/B0TESTBBBB", "price": 319, "rating": 3.5,
             "review_count": 95},
        ],
    )
    plain = make_product(
        "plain",
        name="Matte Liquid Eyeliner",
        brand="Lino",
        quantity={"value": 4.5, "unit": "ml"},
        price=389,
        rating=4.2,
        reviews=5200,
    )
    return certified, greenwashed, plain
