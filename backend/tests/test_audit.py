from factories import make_product

from clover.audit import audit


def test_verified_certification_backs_matching_claim(rulebook):
    eco = audit(
        make_product(claims=["Certified organic"], certifications=[{"id": "cosmos_organic", "verified": True}]),
        rulebook,
    )
    assert eco.score == 40 + 40
    assert eco.verdict == "verified"
    assert eco.verdict_label == "1 certification confirmed"  # says what was checked, not "verified eco"
    assert any(f.kind == "positive" and "backed by COSMOS Organic" in f.title for f in eco.findings)


def test_chemical_free_is_misleading(rulebook):
    eco = audit(make_product(claims=["100% Chemical-Free", "All natural ingredients"]), rulebook)
    assert eco.verdict == "misleading"
    assert eco.score == 40 - 20 - 6
    assert eco.findings[0].kind == "violation"


def test_unconfirmed_certification_earns_nothing(rulebook):
    eco = audit(
        make_product(claims=["Natural"], certifications=[{"id": "cosmos_natural", "verified": False}]),
        rulebook,
    )
    assert eco.score == 40 - 6
    assert eco.verdict == "unverified_claims"
    assert eco.certifications[0].points == 0


def test_certification_outside_its_category_is_ignored(rulebook):
    eco = audit(make_product(certifications=[{"id": "gots", "verified": True}]), rulebook)  # GOTS is for textiles
    assert eco.score == 40
    assert eco.verdict == "no_claims"
    assert eco.findings[0].kind == "info"


def test_extra_certifications_have_diminishing_returns(rulebook):
    eco = audit(
        make_product(certifications=[{"id": "leaping_bunny", "verified": True}, {"id": "cosmos_organic", "verified": True}]),
        rulebook,
    )
    assert eco.score == 40 + 40 + 20 * 0.5


def test_some_claims_backed_some_not_is_partly_verified(rulebook):
    eco = audit(
        make_product(claims=["Cruelty-free", "100% vegan"], certifications=[{"id": "peta_bwb", "verified": True}]),
        rulebook,
    )
    assert eco.verdict == "partly_verified"
    assert eco.score == 40 + 10 - 4


def test_penalties_are_capped(rulebook):
    eco = audit(make_product(claims=["Chemical free", "Organic", "Compostable", "Carbon neutral"]), rulebook)
    assert eco.breakdown.penalties == -40
    assert eco.score == 0


def test_bee_label_backs_energy_claim(rulebook):
    eco = audit(
        make_product(
            category="appliances",
            product_type="air_conditioner",
            quantity={"value": 1, "unit": "pcs"},
            claims=["Energy efficient"],
            certifications=[{"id": "bee_5_star", "verified": True}],
        ),
        rulebook,
    )
    assert eco.score == 80
    assert eco.verdict == "verified"


def test_claim_phrases_match_whole_words_only(rulebook):
    assert [t.id for t in rulebook.match_claim("Eco-Friendly packaging")] == ["eco_generic"]
    assert rulebook.match_claim("With green tea extract") == []
    assert rulebook.match_claim("Supernatural shine") == []


def test_live_product_with_unchecked_claims_is_not_checked_not_flagged(rulebook):
    eco = audit(make_product(claims=["Biodegradable bamboo handle"], live=True), rulebook)
    assert eco.verdict == "not_checked"
    assert eco.verdict_label == "Not yet verified"


def test_live_product_without_claims_has_no_claims(rulebook):
    assert audit(make_product(live=True), rulebook).verdict == "no_claims"


def test_live_product_with_false_claim_is_still_misleading(rulebook):
    assert audit(make_product(claims=["100% Chemical-Free"], live=True), rulebook).verdict == "misleading"


def test_certification_named_on_live_page_earns_half_and_backs_claims(rulebook):
    eco = audit(
        make_product(
            claims=["Certified organic"], certifications=[{"id": "cosmos_organic", "verified": False}], live=True
        ),
        rulebook,
    )
    assert eco.score == 40 + 20
    assert eco.verdict == "not_checked"
    assert any(f.kind == "info" and f.title == "Mentions COSMOS Organic" for f in eco.findings)
    assert not any(f.kind == "warning" for f in eco.findings)


def test_live_unproven_claims_are_shown_but_not_scored_until_checked(rulebook):
    live = make_product("live", claims=["Eco-friendly and biodegradable bamboo"], live=True)
    eco = audit(live, rulebook)
    assert eco.score == rulebook.baseline and eco.verdict == "not_checked"
    warnings = [f for f in eco.findings if f.kind == "warning"]
    assert warnings and all(f.points == 0 and "Not counted" in f.detail for f in warnings)


def test_live_impossible_claim_still_costs_points(rulebook):
    live = make_product("live", claims=["100% chemical free"], live=True)
    eco = audit(live, rulebook)
    assert eco.verdict == "misleading" and eco.score < rulebook.baseline


def test_natural_material_is_not_a_claim(rulebook):
    assert rulebook.match_claim("Crafted with a natural bamboo handle") == []
    assert [t.id for t in rulebook.match_claim("100% natural ingredients")] == ["natural"]
    assert rulebook.match_claim("maintains the natural moisture barrier") == []
    assert rulebook.match_claim("no bathroom confusion, no plastic guilt") == []
    assert [t.id for t in rulebook.match_claim("no plastic packaging")] == ["plastic_free"]
