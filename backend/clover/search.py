"""Turns a shopper's query into matching products: product-type keywords first, fuzzy name/brand match second."""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from rapidfuzz import fuzz

from .catalog import Catalog
from .models import Product, SearchResponse, Weights
from .rank import rank, rating_summary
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
SHORT_WORD_MATCH = 85  # short words are too easily "corrected" into others (sofa -> soap, toys -> Togs)
GENERAL = "general"
OTHER = (GENERAL, "other")  # (category, product_type) of a live product whose type we don't list
# Who a product is for doesn't have to be in its name ("running shoes for men").
_AUDIENCE = frozenset("men man mens women woman womens kids kid boys boy girls girl baby him her gift".split())

# Budget and rating filters, read before anything else ("kajal under ₹300", "4+ stars", "between 200 and 500").
_CUR = r"(?:rs\.?|inr|₹)"
_AMOUNT = rf"{_CUR}?\s*(\d[\d,]*(?:\.\d+)?)\s*(k)?(?:\s*(?:rs|rupees|inr)\b|\s*/-)?"
_RATING = re.compile(
    r"(?:rated|rating)\s*(?:of\s*)?(?:above|over|at ?least)?\s*(\d(?:\.\d)?)\s*\+?(?:\s*stars?)?"
    r"|(?:above|over|at ?least)\s*(\d(?:\.\d)?)\s*stars?"
    r"|(\d(?:\.\d)?)\s*\+\s*(?:stars?|rated|rating)?"
    r"|(\d(?:\.\d)?)\s*stars?\s*(?:and|&|or)\s*(?:above|up|more)"
)
_RANGE = re.compile(rf"(?:between|from)\s+{_AMOUNT}\s*(?:and|to|-)\s*{_AMOUNT}|{_CUR}\s*(\d[\d,]*)\s*(k)?\s*(?:-|to)\s*{_AMOUNT}")
_MAX = re.compile(
    rf"(?:under|below|less than|within|upto|up to|max(?:imum)?|budget(?: of)?|cheaper than|not more than)\s*{_AMOUNT}(?!\s*stars?)"
)
_MIN = re.compile(rf"(?:above|over|more than|min(?:imum)?|at ?least|starting(?: at| from)?)\s*{_AMOUNT}(?!\s*stars?)")


@dataclass(frozen=True)
class ParsedQuery:
    category: str | None
    product_types: tuple[tuple[str, str], ...]  # (category, product_type)
    terms: str  # leftover words for name/brand matching
    min_price: float | None = None
    max_price: float | None = None
    min_rating: float | None = None
    text: str = ""  # the query without its budget/rating words (what we send to stores)


def _amount(number: str, k: str | None) -> float:
    return float(number.replace(",", "")) * (1000 if k else 1)


def read_filters(q: str) -> tuple[str, float | None, float | None, float | None]:
    """Pull price and rating limits out of a query: (rest of query, min price, max price, min rating)."""
    text = q.lower()
    lo = hi = rating = None

    def cut(m: re.Match) -> None:
        nonlocal text
        text = text[: m.start()] + " " + text[m.end():]

    for m in _RATING.finditer(text):
        value = float(next(g for g in m.groups() if g))
        if value <= 5:
            rating = value
            cut(m)
            break
    if m := _RANGE.search(text):
        g = m.groups()
        a, b = (_amount(g[0], g[1]), _amount(g[2], g[3])) if g[0] else (_amount(g[4], g[5]), _amount(g[6], g[7]))
        lo, hi = min(a, b), max(a, b)
        cut(m)
    else:
        if m := _MAX.search(text):
            hi = _amount(m.group(1), m.group(2))
            cut(m)
        if (m := _MIN.search(text)) and (_amount(m.group(1), m.group(2)) > 5 or re.search(_CUR, m.group(0))):
            lo = _amount(m.group(1), m.group(2))
            cut(m)
    return " ".join(text.split()), lo, hi, rating


def within_filters(product: Product, parsed: "ParsedQuery") -> bool:
    """Whether a product's best offer fits the query's budget and rating limits."""
    prices = [l.price for l in product.listings if l.in_stock] or [l.price for l in product.listings]
    best = min(prices)
    if parsed.max_price is not None and best > parsed.max_price:
        return False
    if parsed.min_price is not None and best < parsed.min_price:
        return False
    if parsed.min_rating is not None:
        rating = rating_summary(product.listings).value
        if rating is None or rating < parsed.min_rating:
            return False
    return True


def parse_query(q: str, rb: Rulebook, category: str | None = None) -> ParsedQuery:
    rest, min_price, max_price, min_rating = read_filters(q)
    text = normalize(rest)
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
    return ParsedQuery(
        category=detected, product_types=types, terms=terms,
        min_price=min_price, max_price=max_price, min_rating=min_rating, text=rest,
    )


# Words stores use in a title instead of the one shoppers type ("Samsung Galaxy M35 5G" never says phone).
_PHONE = frozenset("phone mobile smartphone iphone 5g 4g".split())
_SHOES = frozenset("shoe shoes sneaker sneakers trainers".split())
_EARPHONES = frozenset("earphones earphone earbuds headphones headphone headset tws".split())
_SAME_THING = {
    "phone": _PHONE, "mobile": _PHONE, "smartphone": _PHONE, "shoes": _SHOES, "sneakers": _SHOES,
    "earphones": _EARPHONES, "earbuds": _EARPHONES, "headphones": _EARPHONES,
}


def _has_word(word: str, text_words: list[str]) -> bool:
    if not _SAME_THING.get(word, frozenset()).isdisjoint(text_words):
        return True
    return any(
        t == word or t.rstrip("s") == word.rstrip("s") or (len(word) >= 5 and fuzz.ratio(word, t) >= 88)
        for t in text_words
    )


def names_product(terms: str, head: str, name: str) -> bool:
    """Whether a product is what the shopper typed, for searches we have no product type for: the last word
    ("shoes" in "running shoes") must be in the main part of its title, the others anywhere in it."""
    words = [w for w in terms.split() if w not in _AUDIENCE] or terms.split()
    if not words:
        return False
    head_words, name_words = (re.findall(r"\w+", normalize(t)) for t in (head, name))
    # Some stores end a long title with the type instead: "Acer Aspire 3 - (8 GB/512 GB SSD) Thin and Light Laptop".
    in_title = _has_word(words[-1], head_words) or (
        len(name_words) >= 8 and "for" not in name_words and _has_word(words[-1], name_words[-1:])
    )
    return in_title and all(_has_word(w, name_words) for w in words[:-1])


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

    words = [w for w in text.split() if len(w) >= 2]
    scored: list[tuple[int, float, int, str]] = []
    for cand in pool:
        nc = normalize(cand)
        if nc.startswith(text):
            scored.append((0, 100.0, len(cand), cand))
        elif any(w.startswith(text) for w in nc.split()):
            scored.append((1, 95.0, len(cand), cand))
        elif text in nc:
            scored.append((2, 90.0, len(cand), cand))
        elif len(words) > 1 and all(any(cw.startswith(w) or fuzz.ratio(w, cw) >= 80 for cw in nc.split()) for w in words):
            scored.append((3, 85.0, len(cand), cand))  # every word typed appears, in any order: "bamboo toothbrush"
        elif len(text) >= 3 and len(nc) >= 0.6 * len(text):  # a short word inside a long query ("bra" in "toothbrush") isn't a match
            ratio = fuzz.WRatio(text, nc)
            if ratio >= 72:
                scored.append((4, ratio, len(cand), cand))

    # A query naming a product type ("bamboo toothbrush") only gets fuzzy suggestions of that same type,
    # and the query itself leads when nothing starts with it (live search covers it even if the snapshot doesn't).
    wanted = {t for _, t in parse_query(q, rb).product_types}
    if wanted:
        scored = [item for item in scored if item[0] < 4 or {t for _, t in parse_query(item[3], rb).product_types} & wanted]
        if not any(item[0] == 0 for item in scored):
            scored.append((-1, 100.0, 0, q.strip()))

    scored.sort(key=lambda item: (item[0], -item[1], item[2]))
    strong = [item for item in scored if item[0] < 4]
    if len(strong) >= 3:  # loose fuzzy matches only fill in when real matches are scarce
        scored = strong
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
        if best_syn and fuzz.ratio(parsed.terms, best_syn) >= (74 if len(parsed.terms) >= 5 else SHORT_WORD_MATCH):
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
        if best_word and fuzz.ratio(w, best_word) >= (75 if len(w) >= 5 else SHORT_WORD_MATCH):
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
    if reparsed.product_types or (find_products(catalog, reparsed) and fuzz.ratio(norm_q, candidate) >= 85):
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
    effective_parsed = parsed

    if not products and not parsed.product_types and parsed.terms:
        corrected = suggest_correction(parsed.text, catalog.rulebook, catalog, category)
        if corrected:
            did_you_mean = corrected
            corrected_parsed = parse_query(corrected, catalog.rulebook, category)
            # keep the budget/rating limits the shopper typed
            effective_parsed = ParsedQuery(
                category=corrected_parsed.category, product_types=corrected_parsed.product_types,
                terms=corrected_parsed.terms, min_price=parsed.min_price, max_price=parsed.max_price,
                min_rating=parsed.min_rating, text=corrected_parsed.text,
            )
            products = find_products(catalog, effective_parsed)

    products = [p for p in products if within_filters(p, effective_parsed)]
    searchable = bool(effective_parsed.product_types or effective_parsed.terms or category)
    if live is not None and (more or len(products) < 3) and searchable:
        seen_ids = {p.id for p in products}
        for item in live.search(effective_parsed.text, effective_parsed, category, more=more):
            if item.id not in seen_ids and within_filters(item, effective_parsed):
                products.append(item)
                seen_ids.add(item.id)
    results = rank(products, catalog, weights)
    filtered = any(v is not None for v in (parsed.min_price, parsed.max_price, parsed.min_rating))

    message = None
    if not results:
        if not searchable:
            message = 'Tell us what you\'re shopping for, e.g. "organic shampoo".'
        elif filtered:
            message = "No matching products in that price or rating range right now. Try widening it."
        elif live is not None and not effective_parsed.product_types:
            areas = ", ".join(c.label.lower() for c in catalog.rulebook.categories.values() if c.id != GENERAL)
            message = f'We couldn\'t find that in the stores we read just now. Clover knows {areas} best: try "bamboo toothbrush" or "5 star ac".'
        elif live is not None:
            message = "No matching products found in our snapshot or live stores right now."
        else:
            message = "No matches in our product snapshot yet. Live lookup across stores is coming soon."
    elif any(r.id not in catalog.products for r in results[:limit]):
        message = (
            "Live results read from store pages just now. We haven't checked their claims or certifications "
            "with the issuers yet, so their Eco Scores are provisional."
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
        can_load_more=live is not None and not more and searchable,
        dataset=catalog.dataset,
    )
