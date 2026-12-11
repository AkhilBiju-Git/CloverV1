# Clover: Round 2 implementation plan

_Last updated 2026-12-09. Owners: backend, AI and data by Ripunjay (+ Claude); frontend by Akhil._

## 1. Locked decisions

| Topic | Decision |
|---|---|
| Market | India, prices in ₹ |
| Stores | Amazon.in, Flipkart, Nykaa, Myntra, brand D2C sites |
| Categories | All 6: makeup, personal care, home cleaning, kitchen, clothing, appliances |
| Data | Curated **real** product snapshot, plus a **live fallback** for anything not in it |
| Judging | Judges open a live link themselves; we also submit a video and the repo |
| Model API, deployment | Sorted out later by Ripunjay. The backend must work without an LLM until then |
| AI role | **"AI extracts, rules decide."** The LLM reads pages and messy queries. A fixed, explainable rulebook computes every Eco Score |
| Storage | Files in the repo + in-memory for now (a few hundred products). Add Postgres/Redis only when live-fallback caching or price history needs them |

## 2. Repo layout

```
clover/
├── backend/                 # Python 3.13, FastAPI, managed with uv
│   ├── pyproject.toml
│   ├── clover/              # the Python package
│   │   ├── main.py          # entry point: uvicorn clover.main:app
│   │   ├── api.py           # HTTP routes
│   │   ├── models.py        # data shapes (snapshot input + API output)
│   │   ├── rulebook.py      # loads data/rulebook/*.yaml
│   │   ├── catalog.py       # loads the snapshot, product-link lookup
│   │   ├── search.py        # query -> product type -> matching products
│   │   ├── audit.py         # Eco Score + findings (the "rulebook audit")
│   │   ├── rank.py          # price / rating / eco blend + badges
│   │   ├── whatsapp.py      # phase 4
│   │   └── live/            # phase 5: fetch + extract + LLM
│   ├── data/
│   │   ├── rulebook/        # categories, stores, certifications, claim rules (YAML, human-editable)
│   │   └── snapshot/        # product data (JSON)
│   ├── scripts/             # data-collection helpers
│   └── tests/
├── frontend/                # Akhil's. For now just index.html, a bare test page for the API
├── docs/
│   ├── PLAN.md              # this file
│   └── API.md               # the contract the frontend builds against
└── README.md
```

## 3. How the engine works

The deck's 5 steps map onto the code like this:

1. **Fetch**: snapshot files today, live fallback in phase 5 (`catalog.py`, `live/`)
2. **Match**: the same product across stores is one product with several store listings. Matching is done during curation for the snapshot, and by fuzzy match + LLM for live results
3. **Audit**: claims are matched against `claims.yaml` (`audit.py`)
4. **Verify**: certifications are checked against `certifications.yaml` and the issuer registries (`audit.py`)
5. **Rank**: weighted blend chosen with the user's sliders (`rank.py`)

**Eco Score (0–100)**
```
score = 40 (baseline: no evidence either way)
      + verified, relevant certifications (best counts 100%, 2nd 50%, 3rd+ 25%)
      − penalties for claims that can't be true or have no proof (max −40)
```
- *Example, certified eyeliner:* COSMOS Organic (+40) and Leaping Bunny (+20 × 50%) give **90**.
- *Example, "100% chemical-free, all natural" liner with no certificates:* −20 −6 gives **14**.
- Every point change produces a **finding** (violation / warning / positive / info) with a plain-English reason and its source (CCPA Greenwashing Guidelines 2024, or the issuer). This is what the UI shows under "why this score".
- **Verdict** per product: `verified`, `partly_verified`, `unverified_claims`, `misleading` or `no_claims`.

**Ranking**
- Price score = 100 for the cheapest, minus 20 points each time the price doubles (2× pricier = 80, 4× = 60, 32× or more = 0). It uses price per 100 ml / 100 g / piece when sizes are comparable.
- Rating score uses an adjusted average, so 5.0★ from 2 reviews doesn't beat 4.5★ from 5,000.
- Overall = weighted blend (default price 30 / rating 30 / eco 40, adjustable by the user).
- Badges: `best_pick` (never a flagged product — misleading or unverified claims — and never out of stock; there may be none), `lowest_price`, `top_eco`, `flagged`.

## 4. API v1 (full contract will be in docs/API.md)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/search?q=organic eyeliner&price=30&rating=30&eco=40` | Ranked results with offers, Eco Score, findings and badges |
| GET | `/api/products/{id}` | One product scored against similar products, plus top alternatives |
| POST | `/api/check-link` `{url}` | "Is this product legit?" for a pasted Amazon/Flipkart/Nykaa link |
| GET | `/api/categories` | Categories and product types |
| GET | `/api/certifications` | The label registry (for a "how we verify" page) |
| GET | `/api/health` | Status + which dataset is loaded and its date |
| GET/POST | `/webhooks/whatsapp` | Phase 4 |

## 5. Phases

Each phase ends with a check that must pass before moving on.

### Phase 1: Core engine *(done)*
- [x] Project setup (uv, Python 3.13, FastAPI)
- [x] Rulebook YAML: 6 categories, 5 stores, 30 certifications, 15 claim rules
- [x] `models.py`, `rulebook.py`, `catalog.py`, `audit.py`, `rank.py`, `search.py`
- [x] Unit tests: chemical-free gets flagged, certificates we couldn't confirm earn nothing, irrelevant certificates are ignored, the penalty cap holds, unit-price comparison works, review volume affects rating, best pick skips flagged products, longest match wins in search

**Check:** `uv run pytest` passes.

### Phase 2: API, contract and test page *(done)*
- [x] Routes from §4, with CORS open so the frontend can call them
- [x] A **sample** dataset with made-up brands ("Brand A"…), clearly labelled `kind: fixture` in every response, so Akhil can start immediately
- [x] `docs/API.md` with real example responses taken from the running server
- [x] `frontend/index.html`: one plain HTML file to search, move the weight sliders and paste a link (for testing only; Akhil's real UI replaces it)

**Check:** API tests pass. Run the server locally and test it through `index.html`.

### Phase 3: Real product snapshot
- [ ] Target 10–15 products per category (~60–90 products), each listed on 2–4 stores, chosen so every demo query has a certified option, a misleading one and an ordinary one
- [ ] Per product: name, brand, size, price/MRP/rating/review count per store, marketing claims as written on the listing, certifications, plus **evidence** (registry link or licence number) for each certification we mark verified
- [x] `scripts/` helper that reads the product data embedded in a store's page code (the JSON-LD block) where the site provides it (Nykaa, Myntra, Shopify-based brand stores). We fill gaps by hand. Done as `scripts/refresh_snapshot.py`, which re-reads price, MRP, stock and rating for every listing. Myntra refuses automated requests, so its listings stay manual
- [x] Replace the sample data. Responses switch to `kind: snapshot` with the capture date

**Check:** the data loader rejects bad data (unknown store, category or certification). Spot-check 10 random prices against the live pages.

### Phase 4: WhatsApp bot
- [x] Meta WhatsApp Cloud API webhook: the verification handshake, plus receiving messages
- [x] Text query → top 3 picks with price, store, Eco Score and a one-line reason. A link → the same link check as the web app. Plus `help`
- [x] Replies kept short, with a link to the web results page for details

**Check:** webhook tests using recorded sample payloads (done). The real message from our phones moved to Phase 6: the webhook needs a public HTTPS address, which deployment gives us.

### Phase 5: AI + live fallback *(starts when the model API is decided)*
- [ ] **Query understanding**: typos, Hinglish, "kajal for kids under 300" → product type, budget and preferences
- [ ] **Live fallback**: when the snapshot has too few matches, or a link is unknown, find the product on stores, fetch the pages, extract price/rating (JSON-LD first, LLM for the rest) and **claims/certifications (LLM)**, then run the **same rulebook**
  - [x] Unknown links, before the AI step (`linkcheck.py`, `live/storepage.py`): Flipkart and Nykaa pages, and Flipkart app share links, are read live (JSON-LD or Nykaa's page state), the product type comes from the title, claims are found by the rulebook's phrases in the title and description, and the result is ranked against snapshot products. Only those store hosts are ever fetched, checked again on every redirect
  - [ ] Searches with too few snapshot matches
- [ ] Live certifications are shown as "claimed" unless the brand is in our verified list. We never call something verified that we didn't check
- [x] Cache live results (in memory first): link checks are kept for 30 minutes
- [ ] Cross-store matching for live results (fuzzy match, LLM as tie-breaker)

**Check:** tests on recorded pages. A live query answers in under ~10 s.

### Phase 6: Ready for judges
- [ ] Deploy (Ripunjay), with a public URL for the web app and API
- [ ] WhatsApp bot on real phones: Meta app, long-lived token, webhook pointed at the deployed API (moved here from Phase 4)
- [ ] Rate limits on the endpoints that make live/LLM calls
- [ ] Clear empty, error and "live lookup" states in API responses
- [ ] README: run, test and architecture. Write a demo script for the video

**Check:** someone outside the team uses the live link on their phone with no help.

## 6. Needs a decision or an owner

| Item | Needed by | Owner |
|---|---|---|
| Model API provider + key | Phase 5 | Ripunjay |
| Deployment target | Phase 6 | Ripunjay |
| Search API for live fallback (finding product pages across stores) | Phase 5 | TBD. Needs a key |
| Meta developer app + WhatsApp test number | Phase 4 | TBD |
| Review the certification points and India labels (Ecomark, CIPET, BEE) | Phase 3 | Akhil / Ripunjay |

## 7. Risks

- **Amazon/Flipkart block automated page fetches.** Snapshot collection for them is partly manual. Live fallback may only work reliably for sites with structured data (Nykaa, Myntra, brand stores).
- **WhatsApp test mode only messages a handful of numbers registered in advance.** Judges can't message the bot from their own phones unless we register them or go through Meta business verification. The video covers this.
- **Certification checks can't be fully automated.** Registries differ for each issuer, so verified status in the snapshot is checked by hand, and live results stay "claimed".
- **Snapshot prices go stale.** We always show the capture date, and refresh the snapshot before the demo.
