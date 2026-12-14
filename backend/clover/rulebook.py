"""Loads the rulebook (data/rulebook/*.yaml): categories, stores, certifications and claim rules."""

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
RULEBOOK_DIR = DATA_DIR / "rulebook"
CLAIM_KINDS = ("false_absolute", "needs_proof", "vague")


def normalize(text: str) -> str:
    """Lowercase, treat hyphens/underscores as spaces, collapse whitespace."""
    text = text.lower().replace("-", " ").replace("_", " ")
    return re.sub(r"\s+", " ", text).strip()


def phrase_pattern(phrase: str) -> re.Pattern[str]:
    """Match a phrase as whole words inside normalized text."""
    return re.compile(r"(?<!\w)" + re.escape(normalize(phrase)) + r"(?!\w)")


def _claim_pattern(phrase: str, not_before: tuple[str, ...] | list[str] = ()) -> re.Pattern[str]:
    """phrase_pattern, except where the next word shows it describes the product, not a claim ("natural bamboo")."""
    if not not_before:
        return phrase_pattern(phrase)
    skip = "|".join(re.escape(normalize(w)) for w in not_before)
    return re.compile(r"(?<!\w)" + re.escape(normalize(phrase)) + rf"(?!\w)(?! (?:{skip})(?!\w))")


def _label_pattern(phrase: str) -> re.Pattern[str]:
    """Like phrase_pattern, but "5 star" must not match inside a review score like "4.5 star"."""
    return re.compile(r"(?<![\w.])" + re.escape(normalize(phrase)) + r"(?!\w)")


@dataclass(frozen=True)
class Category:
    id: str
    label: str
    product_types: dict[str, tuple[re.Pattern[str], ...]]  # product type -> synonym patterns
    synonyms: dict[str, tuple[str, ...]] = field(default_factory=dict)  # product type -> display phrases


@dataclass(frozen=True)
class Certification:
    id: str
    name: str
    issuer: str
    categories: frozenset[str]
    points: float
    substantiates: frozenset[str]
    covers: str
    verify_url: str | None
    patterns: tuple[re.Pattern[str], ...] = ()  # name + aliases, to spot the label named on a store page


@dataclass(frozen=True)
class ClaimTag:
    id: str
    kind: str
    label: str
    penalty: float
    why: str
    phrases: tuple[str, ...]
    patterns: tuple[re.Pattern[str], ...]


@dataclass(frozen=True)
class Rulebook:
    categories: dict[str, Category]
    certifications: dict[str, Certification]
    claim_tags: dict[str, ClaimTag]
    stores: dict[str, str]  # store id -> display name
    baseline: float
    cert_weights: tuple[float, ...]
    max_penalty: float
    claims_source: str
    claim_words: frozenset[str]  # every word used in claim phrases (to strip from search queries)
    live_store_names: dict[str, str] = field(default_factory=dict)  # live store id -> display name

    def match_claim(self, claim: str) -> list[ClaimTag]:
        text = normalize(claim)
        return [tag for tag in self.claim_tags.values() if any(p.search(text) for p in tag.patterns)]

    def match_certifications(self, text: str, category: str) -> list[Certification]:
        """Certifications relevant to `category` that `text` names (e.g. "FSC certified bamboo handle")."""
        norm = normalize(text)
        found = [
            c for c in self.certifications.values()
            if category in c.categories and any(p.search(norm) for p in c.patterns)
        ]
        # One label per issuer: a page naming "5 star" and "3 star" (BEE) keeps the best band only.
        best: dict[str, Certification] = {}
        for c in found:
            if c.issuer not in best or c.points > best[c.issuer].points:
                best[c.issuer] = c
        return list(best.values())

    def certs_backing(self, tag_id: str, category: str) -> list[Certification]:
        return [c for c in self.certifications.values() if tag_id in c.substantiates and category in c.categories]


@dataclass(frozen=True)
class LiveStore:
    domain: str
    name: str
    categories: frozenset[str]  # empty means search across all categories


@dataclass(frozen=True)
class LiveStoresConfig:
    shopify_stores: tuple[LiveStore, ...]
    hosts: dict[str, str]
    store_names: dict[str, str]


def load_live_stores(root: Path = RULEBOOK_DIR) -> LiveStoresConfig:
    """Load optional data/rulebook/live_stores.yaml (Shopify eco shops and extra hosts)."""
    path = root / "live_stores.yaml"
    if not path.exists():
        return LiveStoresConfig(shopify_stores=(), hosts={}, store_names={})
    raw = _read(path) or {}
    stores: list[LiveStore] = []
    hosts: dict[str, str] = {}
    names: dict[str, str] = {}
    for entry in raw.get("shopify_stores") or []:
        if isinstance(entry, str):
            domain, name, cats = entry.strip().lower().removeprefix("www."), "", frozenset()
        elif isinstance(entry, dict) and entry.get("domain"):
            domain = str(entry["domain"]).strip().lower().removeprefix("www.")
            name = str(entry.get("name") or "").strip()
            cats = frozenset(str(c) for c in (entry.get("categories") or []))
        else:
            continue
        if domain:
            display = name or domain
            stores.append(LiveStore(domain=domain, name=display, categories=cats))
            hosts[domain] = domain
            names[domain] = display
    for host, val in (raw.get("extra_hosts") or {}).items():
        clean = str(host).strip().lower().removeprefix("www.")
        if isinstance(val, dict):
            store_id = str(val.get("id") or clean).strip()
            display = str(val.get("name") or store_id).strip()
        else:
            store_id = str(val or "").strip()
            display = store_id
        if clean and store_id:
            hosts[clean] = store_id
            names[store_id] = display
    return LiveStoresConfig(shopify_stores=tuple(stores), hosts=hosts, store_names=names)


def _read(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_rulebook(root: Path = RULEBOOK_DIR) -> Rulebook:
    categories = {
        cid: Category(
            id=cid,
            label=c["label"],
            product_types={t: tuple(phrase_pattern(s) for s in syns) for t, syns in c["product_types"].items()},
            synonyms={t: tuple(str(s) for s in syns) for t, syns in c["product_types"].items()},
        )
        for cid, c in _read(root / "categories.yaml").items()
    }

    claims = _read(root / "claims.yaml")
    tags: dict[str, ClaimTag] = {}
    for tid, t in claims["tags"].items():
        if t["kind"] not in CLAIM_KINDS:
            raise ValueError(f"claims.yaml: tag {tid!r} has unknown kind {t['kind']!r}")
        tags[tid] = ClaimTag(
            id=tid,
            kind=t["kind"],
            label=t["label"],
            penalty=float(t["penalty"]),
            why=t["why"],
            phrases=tuple(t["phrases"]),
            patterns=tuple(_claim_pattern(p, t.get("not_before", ())) for p in t["phrases"]),
        )

    certs: dict[str, Certification] = {}
    for cid, c in _read(root / "certifications.yaml").items():
        unknown_cats = set(c["categories"]) - categories.keys()
        unknown_tags = set(c["substantiates"]) - tags.keys()
        if unknown_cats or unknown_tags:
            raise ValueError(
                f"certifications.yaml: {cid!r} references unknown categories {sorted(unknown_cats)} "
                f"or claim tags {sorted(unknown_tags)}"
            )
        certs[cid] = Certification(
            id=cid,
            name=c["name"],
            issuer=c["issuer"],
            categories=frozenset(c["categories"]),
            points=float(c["points"]),
            substantiates=frozenset(c["substantiates"]),
            covers=c["covers"],
            verify_url=c.get("verify_url"),
            patterns=tuple(_label_pattern(p) for p in [c["name"], *c.get("aliases", [])]),
        )

    scoring = claims["scoring"]
    return Rulebook(
        categories=categories,
        certifications=certs,
        claim_tags=tags,
        stores={sid: s["name"] for sid, s in _read(root / "stores.yaml").items()},
        baseline=float(scoring["baseline"]),
        cert_weights=tuple(float(w) for w in scoring["cert_weights"]),
        max_penalty=float(scoring["max_penalty"]),
        claims_source=scoring["source"],
        claim_words=frozenset(w for t in tags.values() for p in t.phrases for w in normalize(p).split()),
        live_store_names=load_live_stores(root).store_names,
    )
