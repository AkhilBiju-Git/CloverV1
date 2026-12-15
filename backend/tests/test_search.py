import pytest
from factories import eyeliners

from clover.models import Weights
from clover.search import find_products, parse_query, read_filters, run_search, suggest_correction, suggest_queries


def test_eco_words_are_preferences_not_filters(rulebook, catalog_of):
    parsed = parse_query("organic eyeliner", rulebook)
    assert parsed.category == "makeup"
    assert parsed.product_types == (("makeup", "eyeliner"),)
    found = find_products(catalog_of(*eyeliners()), parsed)
    assert {p.id for p in found} == {"certified", "chemical-free", "plain"}


def test_longest_product_type_wins(rulebook):
    assert parse_query("organic cotton T-Shirt", rulebook).product_types == (("clothing", "t_shirt"),)


def test_brand_name_search(rulebook, catalog_of):
    found = find_products(catalog_of(*eyeliners()), parse_query("herbsy", rulebook))
    assert [p.id for p in found] == ["certified"]


def test_query_with_only_preferences_asks_for_a_product(catalog_of):
    response = run_search(catalog_of(*eyeliners()), "organic", None, Weights(), 10)
    assert response.results == []
    assert "shopping for" in response.message


def test_known_type_missing_from_snapshot_mentions_live_lookup(catalog_of):
    response = run_search(catalog_of(*eyeliners()), "organic mascara", None, Weights(), 10)
    assert response.results == []
    assert "snapshot" in response.message


def test_typo_triggers_did_you_mean_and_recovers_results(catalog_of):
    catalog = catalog_of(*eyeliners())
    response = run_search(catalog, "organic eyelner", None, Weights(), 10)
    assert response.did_you_mean == "organic eyeliner"
    assert [r.id for r in response.results] == ["certified", "plain", "chemical-free"]
    assert suggest_correction("tootbrush", catalog.rulebook, catalog) == "toothbrush"
    assert suggest_correction("xyz123", catalog.rulebook, catalog) is None
    assert suggest_correction("kajl", catalog.rulebook, catalog) == "kajal"
    assert suggest_correction("sofa", catalog.rulebook, catalog) is None  # a real word, not a typo of "soap"


def test_suggest_queries_supports_prefixes_and_typos(catalog_of):
    catalog = catalog_of(*eyeliners())
    assert "toothbrush" in suggest_queries(catalog, "toot")
    assert "toothbrush" in suggest_queries(catalog, "tootb")
    assert "organic eyeliner" in suggest_queries(catalog, "organic eye")


def test_suggestions_stay_on_the_product_typed(catalog_of):
    catalog = catalog_of(*eyeliners())
    got = suggest_queries(catalog, "bamboo toothbrush")
    assert got[0] == "bamboo toothbrush"
    assert "bra" not in got  # "bra" sits inside "toothbrush" but isn't what was asked


@pytest.mark.parametrize("q, expected", [
    ("kajal under 300", ("kajal", None, 300.0, None)),
    ("kajal under ₹300", ("kajal", None, 300.0, None)),
    ("shampoo between 200 and 500", ("shampoo", 200.0, 500.0, None)),
    ("shampoo ₹200-500", ("shampoo", 200.0, 500.0, None)),
    ("5 star ac under 40k", ("5 star ac", None, 40000.0, None)),
    ("ac above rs 30,000", ("ac", 30000.0, None, None)),
    ("toothbrush above 4 stars under 150", ("toothbrush", None, 150.0, 4.0)),
    ("shampoo 4+ stars", ("shampoo", None, None, 4.0)),
    ("1.5 ton 5 star ac", ("1.5 ton 5 star ac", None, None, None)),  # BEE stars, not a rating filter
    ("shampoo 300ml", ("shampoo 300ml", None, None, None)),
])
def test_read_filters(q, expected):
    assert read_filters(q) == expected


def test_budget_filters_results(catalog_of):
    catalog = catalog_of(*eyeliners())
    res = run_search(catalog, "eyeliner under 400", None, Weights(), 10)
    assert {r.id for r in res.results} == {"chemical-free", "plain"}
    res = run_search(catalog, "eyeliner 4+ stars", None, Weights(), 10)
    assert {r.id for r in res.results} == {"certified", "plain"}
    res = run_search(catalog, "eyeliner under 100", None, Weights(), 10)
    assert res.results == [] and "price or rating range" in res.message
