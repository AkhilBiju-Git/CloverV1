from factories import eyeliners

from clover.models import Weights
from clover.search import find_products, parse_query, run_search, suggest_correction, suggest_queries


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


def test_suggest_queries_supports_prefixes_and_typos(catalog_of):
    catalog = catalog_of(*eyeliners())
    assert "toothbrush" in suggest_queries(catalog, "toot")
    assert "toothbrush" in suggest_queries(catalog, "tootb")
    assert "organic eyeliner" in suggest_queries(catalog, "organic eye")
