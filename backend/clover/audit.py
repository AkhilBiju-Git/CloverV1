"""The rulebook audit: turns a product's claims and certifications into an Eco Score with reasons."""

from collections import defaultdict

from .models import CertificationResult, EcoAssessment, Finding, Product, ScoreBreakdown, Verdict
from .rulebook import Rulebook

# A certification named on a live store page that we haven't looked up in the issuer's registry yet.
MENTIONED_CERT_FACTOR = 0.5
_KIND_ORDER = {"violation": 0, "warning": 1, "positive": 2, "info": 3}
VERDICT_LABELS: dict[Verdict, str] = {
    "verified": "Certification confirmed",
    "partly_verified": "Some claims unproven",
    "unverified_claims": "Unverified claims",
    "not_checked": "Not yet verified",
    "misleading": "Claim can't be true",
    "no_claims": "No eco claims",
}


def _verdict_label(verdict: Verdict, confirmed: int) -> str:
    """Say how much is actually confirmed: one certificate is "1 certification confirmed", not "verified eco"."""
    if verdict == "verified":
        return f"{confirmed} certification{'s' if confirmed != 1 else ''} confirmed"
    return VERDICT_LABELS[verdict]


def _join(names: list[str], word: str = "and") -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} {word} {names[-1]}"


def audit(product: Product, rb: Rulebook) -> EcoAssessment:
    category = product.category
    category_label = rb.categories[category].label.lower()
    findings: list[Finding] = []
    earned = []  # (certification, factor): verified ones count fully, ones mentioned on a live page count half
    backed_by: dict[str, list[str]] = defaultdict(list)  # claim tag -> cert names that prove it
    unbacked = False

    # 1. Certifications: only verified, relevant ones earn points.
    for claim in product.certifications:
        cert = rb.certifications[claim.id]
        if category not in cert.categories:
            findings.append(Finding(
                kind="info",
                title=f"{cert.name} doesn't apply to {category_label}",
                detail=f"{cert.name} covers: {cert.covers} It earns no points for this category.",
                points=0,
                source=cert.issuer,
            ))
        elif not claim.verified and product.live:
            earned.append((cert, MENTIONED_CERT_FACTOR))
            for tag in cert.substantiates:
                backed_by[tag].append(cert.name)
        elif not claim.verified:
            unbacked = True
            findings.append(Finding(
                kind="warning",
                title=f"Couldn't confirm {cert.name}",
                detail="The listing mentions this certification, but we couldn't find the product in the "
                "issuer's registry, so it earns no points.",
                points=0,
                source=cert.issuer,
            ))
        else:
            earned.append((cert, 1.0))
            for tag in cert.substantiates:
                backed_by[tag].append(cert.name)

    # Best certification counts fully, the next ones count less (diminishing returns).
    cert_points: dict[str, float] = {}
    for i, (cert, factor) in enumerate(sorted(earned, key=lambda e: -e[0].points * e[1])):
        points = cert.points * factor * rb.cert_weights[min(i, len(rb.cert_weights) - 1)]
        cert_points[cert.id] = points
        if factor == 1.0:
            findings.append(Finding(
                kind="positive",
                title=f"Certified: {cert.name}",
                detail=f"{cert.covers} Confirmed in the issuer's registry.",
                points=round(points, 1),
                source=cert.issuer,
            ))
        else:
            findings.append(Finding(
                kind="info",
                title=f"Mentions {cert.name}",
                detail=f"{cert.covers} The store page names this certification, but we haven't checked the "
                "issuer's registry yet, so it earns half points.",
                points=round(points, 1),
                source=cert.issuer,
            ))

    # 2. Claims: each claim type counts once per product.
    hits: dict[str, list[str]] = {}
    for text in product.claims:
        for tag in rb.match_claim(text):
            hits.setdefault(tag.id, []).append(text)

    penalties = 0.0
    for tag_id, texts in hits.items():
        tag = rb.claim_tags[tag_id]
        quoted = f'"{texts[0]}"'
        if tag.kind == "false_absolute":
            penalties += tag.penalty
            findings.append(Finding(
                kind="violation", title=f"{quoted} can't be true", detail=tag.why,
                points=-tag.penalty, source=rb.claims_source,
            ))
        elif backed_by.get(tag_id):
            findings.append(Finding(
                kind="positive", title=f'"{tag.label}" claim is backed by {_join(backed_by[tag_id])}',
                detail=f"Listing says {quoted}. "
                + ("A certification named on the page supports this claim." if product.live
                   else "A verified certification supports this claim."),
                points=0, source=rb.claims_source,
            ))
        else:
            unbacked = True
            # A live page hasn't been checked against the issuers yet: its unproven claims are shown but don't cost
            # points until they are, just as certifications it names only count half until then.
            penalty = 0.0 if product.live else tag.penalty
            penalties += penalty
            options = [c.name for c in rb.certs_backing(tag_id, category)][:3]
            look_for = f" Look for: {_join(options, 'or')}." if options else ""
            pending = " Not counted in the score until we check this listing." if product.live else ""
            if tag.kind == "vague":
                title, said = f"Vague claim: {quoted}", ""
            else:  # name the claim type: one excerpt can hold several (e.g. "organic, all-natural")
                title, said = f'No certification backs the "{tag.label}" claim', f"Listing says {quoted}. "
            findings.append(Finding(
                kind="warning", title=title, detail=f"{said}{tag.why}{look_for}{pending}",
                points=-penalty, source=rb.claims_source,
            ))

    applied_penalty = min(penalties, rb.max_penalty)
    if penalties > rb.max_penalty:
        findings.append(Finding(
            kind="info",
            title=f"Penalties capped at -{rb.max_penalty:g}",
            detail=f"Claim penalties add up to -{penalties:g}; we cap them at -{rb.max_penalty:g}.",
            points=round(penalties - rb.max_penalty, 1),
        ))

    cert_total = sum(cert_points.values())
    score = round(max(0.0, min(100.0, rb.baseline + cert_total - applied_penalty)))

    verdict: Verdict
    if any(f.kind == "violation" for f in findings):
        verdict = "misleading"
    elif product.live:  # nothing on a live page is checked yet: claims and certifications await verification
        verdict = "not_checked" if earned or unbacked else "no_claims"
    elif earned and not unbacked:
        verdict = "verified"
    elif earned:
        verdict = "partly_verified"
    elif unbacked:
        verdict = "unverified_claims"
    else:
        verdict = "no_claims"

    cert_results = []
    for claim in product.certifications:
        cert = rb.certifications[claim.id]
        cert_results.append(CertificationResult(
            id=cert.id,
            name=cert.name,
            issuer=cert.issuer,
            verified=claim.verified,
            relevant=category in cert.categories,
            points=round(cert_points.get(cert.id, 0.0), 1),
            verify_url=cert.verify_url,
        ))

    findings.sort(key=lambda f: _KIND_ORDER[f.kind])
    return EcoAssessment(
        score=score,
        verdict=verdict,
        verdict_label=_verdict_label(verdict, sum(1 for _, factor in earned if factor == 1.0)),
        breakdown=ScoreBreakdown(
            baseline=rb.baseline, certifications=round(cert_total, 1), penalties=0.0 - applied_penalty
        ),
        certifications=cert_results,
        findings=findings,
    )
