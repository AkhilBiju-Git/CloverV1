# Clover API: contract for the frontend

The backend serves JSON over HTTP. The frontend (web app) and the WhatsApp bot both use it.

- **Local base URL:** `http://localhost:8000`. To start it, see the [README](../README.md). The backend also serves the web app from `frontend/` at `/`, so a deployed site calls the API on its own origin.
- **Interactive docs:** while the server runs, open `http://localhost:8000/docs` to try every endpoint in the browser.
- **CORS** (the browser rule that controls which websites may call an API) is open, so a frontend on any port or domain can call the API.

> **Real data.** Products come from a hand-curated snapshot of real Indian store listings; `dataset.captured_at` says when prices were captured. Every response carries `dataset.kind`. It is `"snapshot"` for real data and `"fixture"` for made-up sample data (now used only in tests). Keep the small "sample data" banner for `"fixture"`.

## Conventions

- Prices are in **₹** (Indian rupees), as numbers (`549.0`). The frontend handles formatting.
- Dates use ISO format (`"YYYY-MM-DD"`).
- Scores are whole numbers from **0 to 100**.
- **Stability promise:** we may add new fields. We will not rename or remove fields without telling you first.

## Endpoints

### `GET /api/search`
Ranked results for a shopper's query.

| Param | Default | Notes |
|---|---|---|
| `q` | required | Free text, 1–200 chars. Example: `organic eyeliner`, `5 star ac`, `herbsy`. Budget and rating limits in the text are applied as filters: `kajal under 300`, `shampoo between 200 and 500`, `ac under 40k`, `toothbrush 4+ stars`. |
| `price`, `rating`, `eco` | `30`, `30`, `40` | Slider weights, 0–100 each. They don't need to add up to 100, but at least one must be above 0. |
| `category` | none | Optional filter: `makeup`, `personal_care`, `home_cleaning`, `kitchen`, `clothing`, `appliances`. |
| `limit` | `12` | 1–50. |
| `more` | `false` | Search more stores live (slower). Only offer it when the last response had `can_load_more: true`. |

Response:
```jsonc
{
  "query": "organic eyeliner",
  "category": "makeup",              // detected (or the one you passed); null if unclear
  "product_types": ["eyeliner"],
  "weights": {"price": 30, "rating": 30, "eco": 40},
  "stores_scanned": ["Amazon.in", "Flipkart", "Nykaa", "Brand store"],   // for the "4 stores scanned" line
  "results": [ /* ProductResult, best first */ ],
  "total_results": 14,               // before `limit`
  "message": null,                   // set when results is empty or include live items: show it to the shopper
  "did_you_mean": null,              // a corrected query we searched instead, e.g. "toothbrush" for "tootbrush"
  "can_load_more": true,             // whether `more=true` could find more products
  "dataset": {"kind": "snapshot", "captured_at": "YYYY-MM-DD", "product_count": 46}
}
```
When `results` is empty, `message` says why, for example *"Tell us what you're shopping for…"* or *"No matches in our product snapshot yet…"*.

### `GET /api/products/{id}`
One product, scored against other products of the same type, plus up to 3 alternatives. It takes the same `price` / `rating` / `eco` params.
```jsonc
{"product": ProductResult, "alternatives": [ProductResult], "weights": {...}, "dataset": {...}}
```
Returns 404 if the id is unknown.

### `POST /api/check-link`
"Is this product legit?" for a product link that the shopper pasted. The backend understands messy store links, for example Amazon links with `/ref=…?keywords=…` or Flipkart links with `?pid=…`.
```jsonc
// request
{"url": "https://www.amazon.in/…/dp/B0XXXXXXXX/ref=…", "weights": {"price": 30, "rating": 30, "eco": 40}}  // weights optional
// response
{"found": true, "source": "snapshot", "message": null, "product": ProductResult, "alternatives": [ProductResult], "weights": {...}, "dataset": {...}}
// link we can't check: found=false, source=null, product=null, alternatives=[], message explains
```
When a link isn't in our snapshot, the backend reads the store page live: Amazon.in, Flipkart, Nykaa and the eco brand stores, including Flipkart app share links (`dl.flipkart.com/s/…`). Then `source` is `"live"`, and `message` says the page was read just now and its Eco Score is provisional. Please show that message with the result. A live check takes a few seconds; the backend also looks for the same product on other stores and adds those offers.

### `GET /api/categories`
`[{"id": "makeup", "label": "Makeup", "product_types": ["eyeliner", "kajal", …]}, …]`

### `GET /api/certifications?category=appliances`
The label registry, for a "how we verify" page. `category` is optional.
`[{"id", "name", "issuer", "categories", "points", "substantiates", "covers", "verify_url"}]`

### `GET /api/health`
`{"status": "ok", "dataset": {...}}`

## ProductResult

```jsonc
{
  "id": "brand-a-herbal-eyeliner",
  "name": "Brand A Herbal Eyeliner",
  "brand": "Brand A",
  "category": "makeup",
  "product_type": "eyeliner",
  "quantity": {"value": 4.0, "unit": "ml"},      // unit: ml | l | g | kg | pcs; may be null
  "image_url": null,
  "best_offer": Offer,                           // cheapest in-stock offer
  "offers": [Offer],                             // every store, cheapest first
  "rating": {"value": 4.57, "count": 1850},      // combined across stores; value may be null
  "eco": EcoAssessment,
  "scores": {"price": 62, "rating": 89, "eco": 90, "overall": 81},
  "badges": ["best_pick", "top_eco"],
  "live": false                                  // true: read from a store page just now, not checked by us
}
```

**Offer**
```jsonc
{
  "store": "nykaa", "store_name": "Nykaa", "url": "https://…",
  "price": 549.0, "mrp": 699.0, "discount_pct": 21,       // mrp and discount_pct may be null
  "unit_price": 13725.0, "unit_label": "per 100 ml",      // for "₹137 per 10 ml"-style display; may be null
  "rating": 4.6, "review_count": 1240, "in_stock": true
}
```

**EcoAssessment**: the "why this score" panel.
```jsonc
{
  "score": 90,
  "verdict": "verified",
  "verdict_label": "Verified eco claims",
  "breakdown": {"baseline": 40.0, "certifications": 50.0, "penalties": 0.0},   // 40 + 50 + 0 = 90
  "certifications": [
    {"id": "cosmos_organic", "name": "COSMOS Organic", "issuer": "…", "verified": true,
     "relevant": true, "points": 40.0, "verify_url": "https://www.cosmos-standard.org/"}
  ],
  "findings": [
    {"kind": "positive", "title": "Certified: COSMOS Organic", "detail": "…", "points": 40.0, "source": "…"},
    {"kind": "positive", "title": "\"Certified organic\" is backed by COSMOS Organic", "detail": "…", "points": 0.0, "source": "…"}
  ]
}
```
The score is `baseline + certifications + penalties`, limited to the range 0–100.

A misleading product looks like this:
```jsonc
{
  "score": 14, "verdict": "misleading", "verdict_label": "Claim can't be true",
  "breakdown": {"baseline": 40.0, "certifications": 0.0, "penalties": -26.0},
  "certifications": [],
  "findings": [
    {"kind": "violation", "title": "\"100% chemical-free\" can't be true",
     "detail": "Everything, including water, plant oils and herbal extracts, is made of chemicals…", "points": -20.0,
     "source": "CCPA Guidelines for Prevention and Regulation of Greenwashing or Misleading Environmental Claims (India, Oct 2024)"},
    {"kind": "warning", "title": "No certification backs the \"Natural\" claim",
     "detail": "Listing says \"All natural ingredients\". … Look for: COSMOS Organic, COSMOS Natural or USDA Organic.", "points": -6.0, "source": "…"}
  ]
}
```

### Value meanings (suggested UI treatment)

| `eco.verdict` | Meaning | Suggested style |
|---|---|---|
| `verified` | Every eco claim is backed by a verified certification | green |
| `partly_verified` | Has a verified certification, but some claims lack proof | light green / amber |
| `unverified_claims` | Makes eco claims with no proof | amber |
| `not_checked` | A live product whose claims or named certifications we haven't checked yet (neutral, not a warning) | blue-grey |
| `misleading` | Makes a claim that can't be true (e.g. "chemical-free") | red |
| `no_claims` | Makes no eco claims at all (neutral) | grey |

| `findings[].kind` | Meaning |
|---|---|
| `violation` | A claim that can't be true. Always listed first |
| `warning` | A claim with no proof, or a certification we couldn't confirm |
| `positive` | A verified certification, or a claim it backs |
| `info` | Context, e.g. a certification that doesn't apply to this category, or one named on a live page that we haven't checked yet (earns half points) |

| `badges[]` | Meaning |
|---|---|
| `best_pick` | Highest overall score among products that aren't flagged and are in stock. At most one per response, and possibly none |
| `lowest_price` | Cheapest product (by unit price when sizes are comparable) |
| `top_eco` | Highest Eco Score (only when Eco Scores differ) |
| `flagged` | Verdict is `misleading` or `unverified_claims` |

## Links from the WhatsApp bot

Bot replies link to the web app (its address is set by `CLOVER_WEB_URL`). Please support these two on page load:

- `<web app>/?q=organic+shampoo`: run this search and show the results.
- `<web app>/?product=<id>`: show this product's detail, from `GET /api/products/{id}`.
- `<web app>/?url=<product link>`: check this link, with `POST /api/check-link`.

## Errors

- **422**: invalid input, such as every weight at 0, an unknown `category` or an empty `q`. The body is `{"detail": …}`.
- **404**: unknown product id.
- **429**: too many searches or link checks from one address (30 searches / 10 link checks a minute). `detail` is a message to show; `Retry-After` says how many seconds to wait.
