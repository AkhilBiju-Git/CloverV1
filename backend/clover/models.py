"""Data shapes: snapshot input (what we curate) and API output (what the frontend gets)."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, model_validator

# --- Snapshot input -----------------------------------------------------------


class Quantity(BaseModel):
    value: float = Field(gt=0)
    unit: Literal["ml", "l", "g", "kg", "pcs"]


class Listing(BaseModel):
    """One product as sold on one store."""

    store: str
    url: str
    price: float = Field(gt=0, description="Selling price in ₹")
    mrp: float | None = Field(default=None, gt=0, description="Printed MRP in ₹")
    rating: float | None = Field(default=None, ge=0, le=5)
    review_count: int = Field(default=0, ge=0)
    in_stock: bool = True


class CertClaim(BaseModel):
    """A certification the product carries, and whether we confirmed it with the issuer."""

    id: str
    verified: bool = False
    evidence: str | None = Field(default=None, description="Registry link or licence number we checked")


class Product(BaseModel):
    """One product, possibly sold on several stores (listings)."""

    id: str
    name: str
    brand: str
    category: str
    product_type: str
    quantity: Quantity | None = None
    image_url: str | None = None
    claims: list[str] = Field(default_factory=list, description="Marketing claims as written on the listing")
    certifications: list[CertClaim] = Field(default_factory=list)
    listings: list[Listing] = Field(min_length=1)
    live: bool = Field(default=False, description="Read from a store page just now, not curated and checked by us")


DatasetKind = Literal["fixture", "snapshot"]


class SnapshotFile(BaseModel):
    kind: DatasetKind
    captured_at: date
    note: str | None = None
    products: list[Product]


# --- API output ---------------------------------------------------------------


class Weights(BaseModel):
    """How much the shopper cares about each factor (0-100 each)."""

    price: int = Field(30, ge=0, le=100)
    rating: int = Field(30, ge=0, le=100)
    eco: int = Field(40, ge=0, le=100)

    @model_validator(mode="after")
    def _not_all_zero(self) -> "Weights":
        if self.price + self.rating + self.eco == 0:
            raise ValueError("At least one weight must be above 0")
        return self


class Offer(BaseModel):
    store: str
    store_name: str
    url: str
    price: float
    mrp: float | None
    discount_pct: int | None
    unit_price: float | None = Field(description="Price per unit_label, e.g. ₹ per 100 ml")
    unit_label: str | None
    rating: float | None
    review_count: int
    in_stock: bool


FindingKind = Literal["violation", "warning", "positive", "info"]


class Finding(BaseModel):
    kind: FindingKind
    title: str
    detail: str
    points: float = Field(description="Effect on the Eco Score")
    source: str | None = None


class CertificationResult(BaseModel):
    id: str
    name: str
    issuer: str
    verified: bool
    relevant: bool
    points: float
    verify_url: str | None


Verdict = Literal["verified", "partly_verified", "unverified_claims", "not_checked", "misleading", "no_claims"]


class ScoreBreakdown(BaseModel):
    baseline: float
    certifications: float
    penalties: float


class EcoAssessment(BaseModel):
    score: int
    verdict: Verdict
    verdict_label: str
    breakdown: ScoreBreakdown
    certifications: list[CertificationResult]
    findings: list[Finding]


class RatingSummary(BaseModel):
    value: float | None
    count: int


class Scores(BaseModel):
    price: int
    rating: int
    eco: int
    overall: int


Badge = Literal["best_pick", "best_value", "lowest_price", "top_eco", "flagged"]


class ProductResult(BaseModel):
    id: str
    name: str
    brand: str
    category: str
    product_type: str
    quantity: Quantity | None
    image_url: str | None
    best_offer: Offer
    offers: list[Offer]
    rating: RatingSummary
    eco: EcoAssessment
    scores: Scores
    badges: list[Badge]
    live: bool = False


class DatasetInfo(BaseModel):
    kind: DatasetKind
    captured_at: date
    product_count: int


class SearchResponse(BaseModel):
    query: str
    category: str | None
    product_types: list[str]
    weights: Weights
    stores_scanned: list[str]
    results: list[ProductResult]
    total_results: int = 0
    message: str | None
    did_you_mean: str | None = None
    can_load_more: bool = False
    dataset: DatasetInfo


class SuggestResponse(BaseModel):
    query: str
    suggestions: list[str]


class ProductDetail(BaseModel):
    product: ProductResult
    alternatives: list[ProductResult]
    weights: Weights
    dataset: DatasetInfo


class LinkCheckRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    weights: Weights | None = None


class LinkCheckResponse(BaseModel):
    found: bool
    source: Literal["snapshot", "live"] | None = Field(
        default=None, description="snapshot: curated and checked by us. live: read from the store page just now"
    )
    message: str | None
    product: ProductResult | None
    alternatives: list[ProductResult]
    weights: Weights
    dataset: DatasetInfo


class CategoryOut(BaseModel):
    id: str
    label: str
    product_types: list[str]


class CertificationOut(BaseModel):
    id: str
    name: str
    issuer: str
    categories: list[str]
    points: float
    substantiates: list[str]
    covers: str
    verify_url: str | None
