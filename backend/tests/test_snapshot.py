"""Guards the product data we ship: catches typos in data/snapshot before the server does."""

import pytest
from factories import make_product

from clover.catalog import Catalog


def test_shipped_snapshot_loads(rulebook):
    catalog = Catalog.load(rulebook)
    assert catalog.products


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"store": "snapdeal"}, "unknown store"),
        ({"category": "toys"}, "unknown category"),
        ({"product_type": "lipgloss"}, "not listed under"),
        ({"certifications": [{"id": "made_up_label"}]}, "unknown certification"),
    ],
)
def test_bad_product_data_is_rejected(catalog_of, fields, error):
    with pytest.raises(ValueError, match=error):
        catalog_of(make_product(**fields))


def test_same_listing_in_two_products_is_rejected(catalog_of):
    with pytest.raises(ValueError, match="appears in"):
        catalog_of(make_product("one"), make_product("two", listings=make_product("one").model_dump()["listings"]))
