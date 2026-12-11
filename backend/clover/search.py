"""Turns a shopper's query into matching products: product-type keywords first, fuzzy name/brand match second."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from rapidfuzz import fuzz

from .catalog import Catalog
from .models import Product, SearchResponse, Weights
from .rank import rank
from .rulebook import Rulebook, normalize

if TYPE_CHECKING:
    from .live.websearch import LiveSearcher

# Words that say nothing about *which* product the shopper wants.
_FILLER = frozenset(
    "a an the for with and or in of to my me i need want show find best good top cheap cheapest "
    "affordable buy price prices under below online india please".split()
)
# Preference words (on top of every word used in claim phrases), e.g. "organic", "eco", "vegan".
_PREFERENCE = frozenset("eco green certified herbal safe".split())
FUZZY_THRESHOLD = 80


@dataclass(frozen=True)
class ParsedQuery:
    category: str | None
    product_types: tuple[tuple[str, str], ...]  # (category, product_type)
    terms: str  # leftover words for name/brand matching


def parse_query(q: str, rb: Rulebook, category: str | None = None) -> ParsedQuery:
    text = normalize(q)
    matches = []  # (start, end, category, product_type)
    for cat in rb.categories.values():
        if category and cat.id != category:
            continue
        for ptype, patterns in cat.product_types.items():
            for pattern in patterns:
                matches += [(m.start(), m.end(), cat.id, ptype) for m in pattern.finditer(text)]

    # Longest match wins: "t shirt" beats the "shirt" inside it.
    kept = [
        m for m in matches
        if not any(o[0] <= m[0] and m[1] <= o[1] and (o[1] - o[0]) > (m[1] - m[0]) for o in matches)
    ]
    types = tuple(dict.fromkeys((c, t) for _, _, c, t in kept))
    categories = {c for c, _ in types}
    detected = category or (next(iter(categories)) if len(categories) == 1 else None)

    ignore = _FILLER | _PREFERENCE | rb.claim_words
    terms = " ".join(w for w in text.split() if w not in ignore)
    return ParsedQuery(category=detected, product_types=types, terms=terms)


def find_products(catalog: Catalog, parsed: ParsedQuery) -> list[Product]:
    products = list(catalog.products.values())
    if parsed.product_types:
        wanted = set(parsed.product_types)
        return [p for p in products if (p.category, p.product_type) in wanted]
    if parsed.category:
        products = [p for p in products if p.category == parsed.category]
        if not parsed.terms:
            return products
    if not parsed.terms:
        return []
    return [
        p for p in products
        if fuzz.token_set_ratio(parsed.terms, normalize(f"{p.brand} {p.name} {p.product_type}")) >= FUZZY_THRESHOLD
    ]


def _synonym_phrases(rb: Rulebook, category: str | None = None) -> list[str]:
    """Canonical product-type phrases from categories.yaml (falls back to type keys in tests)."""
    phrases: list[str] = []
    for cat in rb.categories.values():
        if category and cat.id != category:
            continue
        for ptype in cat.product_types:
            syns = cat.synonyms.get(ptype)
            if syns:
                phrases.extend(syns)
            else:
                phrases.append(ptype.replace("_", " "))
    return list(dict.fromkeys(phrases))


def suggest_queries(catalog: Catalog, q: str, limit: int = 8) -> list[str]:
    """Google-style autocomplete suggestions from product types, eco variants, brands, and catalog items."""
    rb = catalog.rulebook
    pool: list[str] = []
    seen_norm: set[str] = set()

    def add(phrase: str) -> None:
        key = normalize(phrase)
        if key and key not in seen_norm:
            seen_norm.add(key)
            pool.append(phrase.strip())

    # 1. Primary product types + eco-friendly variants first.
    for cat in rb.categories.values():
        for ptype in cat.product_types:
            syns = cat.synonyms.get(ptype)
            primary = syns[0] if syns else ptype.replace("_", " ")
            add(primary)
            if cat.id in ("makeup", "personal_care", "home_cleaning", "clothing"):
                add(f"organic {primary}")
            for syn in (syns or ())[1:]:
                add(syn)

    # 2. Brands & real product names from the catalog.
    for p in catalog.products.values():
        add(p.brand)
        add(p.name)

    text = normalize(q)
    if not text:
        popular = ["shampoo", "bamboo toothbrush", "organic eyeliner", "kajal", "5 star ac", "laundry detergent", "dishwash", "t-shirt"]
        # Ensure bamboo toothbrush / popular items from pool come cleanly
        out = [p for p in popular if p in pool or any(normalize(x) == normalize(p) for x in pool)]
        for item in pool:
            if len(out) >= limit:
                break
            if item not in out:
                out.append(item)
        return out[:limit]

    scored: list[tuple[int, float, int, str]] = []
    for cand in pool:
        nc = normalize(cand)
        if nc.startswith(text):
            scored.append((0, 100.0, len(cand), cand))
        elif any(w.startswith(text) for w in nc.split()):
            scored.append((1, 95.0, len(cand), cand))
        elif text in nc:
            scored.append((2, 90.0, len(cand), cand))
        elif len(text) >= 3:
            ratio = fuzz.WRatio(text, nc)
            if ratio >= 72:
                scored.append((3, ratio, len(cand), cand))

    scored.sort(key=lambda item: (item[0], -item[1], item[2]))
    return [item[3] for item in scored[:limit]]


def suggest_correction(q: str, rb: Rulebook, catalog: Catalog, category: str | None = None) -> str | None:
    """Suggest a 'Did you mean ...?' correction when an unrecognized query looks like a typo."""
    norm_q = normalize(q)
    if not norm_q:
        return None

    synonyms = _synonym_phrases(rb, category)
    norm_syns = {normalize(s): s for s in synonyms if normalize(s)}
    words = norm_q.split()

    # Build token vocabulary from synonyms, eco preferences, and catalog brands/names.
    known_words: set[str] = set(_FILLER | _PREFERENCE | rb.claim_words)
    for ns in norm_syns:
        known_words.update(w for w in ns.split() if len(w) >= 2)
    for p in catalog.products.values():
        known_words.update(w for w in normalize(f"{p.brand} {p.name}").split() if len(w) >= 3)

    # Try full-phrase synonym match on non-filler/non-preference words (e.g. "air conditoner").
    parsed = parse_query(q, rb, category)
    if parsed.terms:
        best_syn = max(norm_syns.keys(), key=lambda s: fuzz.ratio(parsed.terms, s), default="")
        if best_syn and fuzz.ratio(parsed.terms, best_syn) >= 74:
            prefix = [w for w in words if w in (_PREFERENCE | rb.claim_words)]
            candidate = " ".join([*prefix, norm_syns[best_syn]]).strip()
            if candidate and candidate != norm_q:
                return candidate

    # Fall back to correcting misspelled tokens individually (e.g. "bamboo tootbrush" -> "bamboo toothbrush").
    corrected_tokens: list[str] = []
    changed = False
    for w in words:
        if len(w) < 3 or w in known_words:
            corrected_tokens.append(w)
            continue
        best_word = max(
            (kw for kw in known_words if abs(len(kw) - len(w)) <= 3),
            key=lambda kw: fuzz.ratio(w, kw),
            default="",
        )
        if best_word and fuzz.ratio(w, best_word) >= 75:
            corrected_tokens.append(best_word)
            changed = True
        else:
            corrected_tokens.append(w)

    if not changed:
        return None
    candidate = " ".join(corrected_tokens)
    if candidate == norm_q:
        return None
    reparsed = parse_query(candidate, rb, category)
    if reparsed.product_types or find_products(catalog, reparsed):
        return candidate
    return None


def run_search(
    catalog: Catalog,
    q: str,
    category: str | None,
    weights: Weights,
    limit: int,
    *,
    live: "LiveSearcher | None" = None,
    more: bool = False,
) -> SearchResponse:
    parsed = parse_query(q, catalog.rulebook, category)
    products = find_products(catalog, parsed)
    did_you_mean: str | None = None
    effective_q, effective_parsed = q, parsed

    if not products and not parsed.product_types and parsed.terms:
        corrected = suggest_correction(q, catalog.rulebook, catalog, category)
        if corrected:
            did_you_mean = corrected
            effective_q = corrected
            effective_parsed = parse_query(corrected, catalog.rulebook, category)
            products = find_products(catalog, effective_parsed)

    if live is not None and (more or len(products) < 3) and (effective_parsed.product_types or effective_parsed.terms or category):
        seen_ids = {p.id for p in products}
        for item in live.search(effective_q, effective_parsed, category, more=more):
            if item.id not in seen_ids:
                products.append(item)
                seen_ids.add(item.id)
    results = rank(products, catalog, weights)

    message = None
    if not results:
        if not effective_parsed.product_types and not effective_parsed.terms and not category:
            message = 'Tell us what you\'re shopping for, e.g. "organic shampoo".'
        elif live is not None:
            message = "No matching products found in our snapshot or live stores right now."
        else:
            message = "No matches in our product snapshot yet. Live lookup across stores is coming soon."
    elif any(r.id not in catalog.products for r in results[:limit]):
        message = (
            "Live results read from store pages just now. We haven't checked their certifications yet, "
            "so eco claims on live items count as unverified."
        )

    return SearchResponse(
        query=q,
        category=effective_parsed.category,
        product_types=[t for _, t in effective_parsed.product_types],
        weights=weights,
        stores_scanned=catalog.store_names(products),
        results=results[:limit],
        total_results=len(results),
        message=message,
        did_you_mean=did_you_mean,
        dataset=catalog.dataset,
    )
