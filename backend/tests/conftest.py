from datetime import date

import pytest

from clover.catalog import Catalog
from clover.rulebook import load_rulebook


@pytest.fixture(scope="session")
def rulebook():
    return load_rulebook()


@pytest.fixture
def catalog_of(rulebook):
    """Build a catalog from products made with tests/factories.py."""

    def build(*products):
        return Catalog(list(products), rulebook, "fixture", date(2026, 12, 9))

    return build
