# investbot: Holdings Look-Through

**Date:** 2026-08-25
**Status:** Draft — approved for planning
**Scope:** Subsystem 6

## Context

`funds.py` is honest that its fossil number is a GICS sector proxy and
that Yahoo exposes only a fund's top ten holdings. Every exposure figure
in the system is therefore computed from fund-level metadata, never from
what the funds actually hold.

Three consequences, in ascending order of how much they matter:

1. **Concentration is unmeasurable.** SUSL, ESML, and ETHO are all US
   ESG-screened equity and together are roughly 40% of the book.
   Whatever single names they share are held once at the fund level and
   several times over in reality, and nothing can currently see that.
2. **`portfolio.toml` goal #4 rests on fund descriptions.** "Emerging
   markets: currently ZERO" is inferred from ESGD being an EAFE fund, not
   measured.
3. **`substitutes.py` ranks alternatives by return correlation**, which
   measures *exposure equivalence*. The question wash-sale law asks is
   *substantial identity*. Correlation cannot distinguish the two: funds
   can correlate 0.98 holding entirely different names (a safe
   substitute) or 0.98 holding the same names (a risky one).

Point 3 is why this is being built now rather than eventually. The
ETF-level loss-harvesting program depends on a pre-vetted substitute map,
and without look-through that map rests on a metric that cannot answer
the question being asked of it.

## The sourcing decision

**Rejected: per-issuer holdings files.** iShares, First Trust, Amplify,
SPDR and Invesco each publish holdings on their fund pages in different
formats behind undocumented URLs. That is N adapters with N failure
modes, and it reproduces exactly the fragility `yahoo.py` documents about
unofficial endpoints — except once per issuer.

**Chosen: SEC N-PORT-P filings.** Every registered fund files N-PORT-P in
one uniform XML schema. One parser covers every fund, the source is
official and free, requires no API key, and gives complete holdings
rather than a top-ten.

Verified against live endpoints on 2026-08-25. Per holding the filing
carries:

| Field | Use |
|---|---|
| `name`, `cusip`, `isin`, `lei` | Issuer identity, four ways |
| `balance`, `valUSD`, `pctVal` | Exact weight within the fund |
| `assetCat`, `issuerCat` | Equity vs debt, corporate vs sovereign |
| `invCountry` | Country exposure, already in the file |

### Resolution path

Each hop confirmed working on 2026-08-25:

1. `https://www.sec.gov/files/company_tickers_mf.json` → ticker maps to
   `(cik, seriesId)`. SUSL → `(1100663, S000065418)`.
2. `browse-edgar?CIK=<seriesId>&type=NPORT-P&output=atom` → that series'
   filings, newest first.
3. The accession's `primary_doc.xml` → the full holdings list.

EDGAR requires a `User-Agent` header carrying contact information and
permits 10 requests/second. Nine funds at two to three requests each is
well inside that.

## Coverage of the actual portfolio

| Bucket | Value | Share | Status |
|---|---|---|---|
| N-PORT (SUSL, ESGD, ESML, BGRN, SUSC, TIP, GRID, NUKZ) | $990,634 | 66.7% | Full look-through |
| Single-asset trusts (GLDM, SLV, FXF) | $104,025 | 7.0% | Known by construction |
| Treasuries held directly | $118,066 | 7.9% | Already known |
| SWVXX | $105,976 | 7.1% | Files N-PORT (CIK 857156) |
| **ETHO** | $120,279 | **8.1%** | **Unresolved** |

ETHO is a registered ETF and does file, but is absent from the SEC's fund
ticker index — Amplify's CIK 1633061 lists eighteen tickers and ETHO is
not among them. A fallback resolver via EDGAR full-text search on fund
name is in scope; **shipping with ETHO unresolved is acceptable** and is
in fact useful, because it exercises the unknown-coverage path against a
real gap instead of a hypothetical one.

**Filing lag is roughly eight weeks.** SUSL's latest filing is dated
2026-07-27 for period 2026-06-30, on a quarterly cadence. Irrelevant for
structural analysis, and reported rather than hidden.

## Decisions

| Decision | Choice | Reason |
|---|---|---|
| Source | SEC N-PORT-P | One schema for every fund; official and stable |
| Issuer join key | LEI → CUSIP-6 → normalized name | The same issuer appears under different CUSIPs across funds; CUSIP's first six digits are the issuer, the last three issue and check |
| Overlap metric | `Σ min(w_a, w_b)` over shared issuers | Symmetric, and since each fund's weights sum to ~1 it reads as the duplicated fraction |
| Concentration metric | Portfolio issuer weight, plus effective-N = `1/Σwᵢ²` | Answers "how many companies do you own", not "how many funds" |
| Cache key | `(seriesId, repPdDate)` | Immutable history; never needs invalidation |
| Unresolvable fund | Reported as unresolved with a reason | Never silently dropped from the denominator |
| Math type | float | Statistical summaries of weights, not money that settles |

### Rejected: a hardcoded substantial-identity threshold

The IRS has never defined "substantially identical" for ETFs tracking
different indices. Encoding a threshold would state a legal conclusion
the system is not entitled to reach. Overlap is reported as a number and
accompanied by `SUBSTANTIAL_IDENTITY_CAVEAT`, in the mould of
`FOSSIL_PROXY_CAVEAT`:

> The IRS has never defined "substantially identical" for ETFs tracking
> different indices. Holdings overlap is evidence, not a legal test.

### Rejected: treating unknown overlap as low overlap

A substitute whose overlap cannot be computed is reported `unknown` and
never labelled safe. This mirrors the ledger rule that `harvest` emits
candidates only at `exact` basis confidence. An unmeasured overlap
presented as a small one is how a wash sale gets recommended.

### Deferred: fossil classification

N-PORT gives issuer *identity*, not issuer *classification*. It says the
fund holds Radian Group; it does not say whether Radian is a fossil
company. Retiring `FOSSIL_PROXY_CAVEAT` needs an external reference list
(Carbon Underground 200, the Global Oil & Gas Exit List, or
CUSIP→ticker→sector via yfinance), which carries its own licensing and
staleness questions. That is a second cycle. **`FOSSIL_PROXY_CAVEAT`
stays exactly as it is** — this subsystem does not weaken it.

## Architecture

| Module | Responsibility | Boundary |
|---|---|---|
| `edgar.py` | The only module that touches sec.gov | As `auth.py` owns schwab-py, `yahoo.py` owns yfinance, `ledger.py` owns sqlite3 |
| `lookthrough.py` | Issuer aggregation, overlap, country exposure, coverage | Pure: no I/O, no clock, as `rebalance.py` and `deploy.py` |

`edgar.py` caches to `.cache/edgar/`, mirroring `.cache/yahoo/`. Holdings
keyed by `(seriesId, repPdDate)` are immutable, so a cache hit is always
correct and the cache never needs invalidating.

### Data flow

```
symbol ──► ticker_to_series (company_tickers_mf.json, cached)
              │
              └─► seriesId ──► latest_filing (browse-edgar atom)
                                  │
                                  └─► accession ──► fetch_holdings
                                                       │
                                                       ▼
                                              list[Holding]  (edgar.py ends here)
                                                       │
  {symbol: portfolio_weight} ──────────────────────────┤
                                                       ▼
                                         lookthrough.py (pure)
                                                       │
                        ┌──────────────────────────────┼─────────────────┐
                        ▼                              ▼                 ▼
                 issuer_weights              overlap_matrix      country_exposure
                        └──────────────── LookthroughReport ─────────────┘
```

### Single-asset trusts

GLDM, SLV and FXF are commodity and currency trusts, not registered
investment companies, and file no N-PORT. Their holdings are not unknown
— they are gold, silver and Swiss francs respectively. They are declared
in `portfolio.toml` as single-asset and contribute to country/asset
exposure without being an unresolved gap. A single-asset declaration is
a statement of fact about the instrument, not an estimate.

## Coverage reporting

Every look-through figure carries a `LookthroughReport`:

- `resolved_fraction` — share of portfolio value with real holdings data
- `unresolved` — symbol and reason, one entry per gap
- `oldest_period` — the earliest `repPdDate` contributing. Blending a Q2
  filing with a Q1 filing is disclosed, never silently averaged
- `weight_sums` — each fund's `Σ pctVal`. Derivatives and cash mean this
  does not reliably total 100%; reporting it beats assuming it

This follows `funds.SectorExposure.coverage` and `history.CoverageReport`:
an exposure number without its coverage silently describes only part of
the portfolio.

## Reporting surfaces

- `investbot lookthrough` — top issuers by true portfolio weight, the
  contributing funds for each, and effective-N
- `investbot overlap` — pairwise overlap matrix across held funds
- `investbot substitutes` — gains an overlap column beside correlation,
  with the caveat
- MCP `get_lookthrough`, `get_overlap` — read-only, like every other tool

## Error handling

Fail closed, per the standing rule:

- An N-PORT document that does not parse **raises**. It is not partially
  consumed.
- A ticker that resolves to no series is `unresolved`, with the reason —
  not an empty holdings list, which would read as a fund holding nothing.
- A holding with no usable issuer identifier at all is counted toward the
  fund's weight sum but excluded from issuer aggregation, and the count
  of such holdings is reported.
- An EDGAR fetch failure surfaces; it never falls back to stale data
  silently. A cache hit is not a fallback — it is keyed by report period
  and is therefore the same document.

## Testing

Offline, as the default suite must never touch the network. `edgar.py`
takes an injected fetcher, matching the `downloader` and `ticker_factory`
seams `yahoo.py` already uses.

- Parsing a real trimmed N-PORT document yields expected holdings
- Issuer join collapses two CUSIPs sharing a CUSIP-6 into one issuer
- LEI wins over CUSIP-6 when both are present
- Overlap of a fund with itself is 1.0; with a disjoint fund, 0.0
- Overlap is symmetric: `overlap(a, b) == overlap(b, a)`, since
  `min` is. Asserted, because an asymmetric result means the shared-issuer
  join differs by direction, which is a join bug
- Effective-N of an equal-weighted N-issuer portfolio is N
- An unresolved symbol lowers `resolved_fraction` and appears in
  `unresolved` with its reason
- `oldest_period` reflects the earliest contributing filing
- A substitute with unknown overlap is `unknown`, never safe
- Cache round-trip returns an identically shaped result

### Fixtures

N-PORT filings are public documents. Unlike the Schwab fixtures they need
no anonymization and are committed verbatim, trimmed to a few holdings
for size.

**The private half is the weights.** A fixture pairing real holdings with
real portfolio weights would leak the portfolio through the back door.
Test portfolio weights are synthetic, and
`test_fixture_anonymization.py` is extended to enforce it.

### New boundary tests

- Only `edgar.py` may reference `sec.gov` or import the EDGAR client
- `lookthrough.py` contains no I/O and no clock read
- No look-through figure is emitted without its coverage report
- No substitute is labelled safe on unknown overlap
- `funds.py` still prints `FOSSIL_PROXY_CAVEAT`; this subsystem does not
  weaken it

## Out of scope

- Fossil and sector classification of issuers (deferred above)
- Look-through of bond funds beyond issuer and country. Duration,
  credit-quality and sector aggregation for BGRN, SUSC and TIP is a
  different analysis
- Any trading. This subsystem reports, as `tlh.py` does
- Historical look-through. Only the latest filing per fund is fetched;
  tracking how holdings drift over time is a separate concern

## Risks

| Risk | Mitigation |
|---|---|
| Issuer join under-matches, understating overlap | LEI-first with CUSIP-6 fallback; tests assert both paths; unmatched-identifier count is reported |
| Eight-week filing lag misread as current | `oldest_period` on every report |
| ETHO's 8.1% gap read as "no overlap" | Unknown is never safe; the gap is named in output |
| EDGAR URL shapes change | Confined to `edgar.py`; a break costs one file, as with `yahoo.py` |
| N-PORT for large bond funds is slow to fetch and parse | Cached by immutable key; fetched once per report period |
| Overlap numbers invite a legal conclusion | `SUBSTANTIAL_IDENTITY_CAVEAT` on every surface that prints one |

## What this is expected to find

Recorded in advance so the result can be checked honestly rather than
rationalized afterwards:

1. True top-10 single-name concentration materially exceeds what the
   fund-level view suggests, driven by SUSL/ESML/ETHO overlap.
2. `intl_core` is genuinely EM-free, confirming goal #4 from
   `invCountry` rather than from fund marketing copy.

If neither holds, the subsystem still earns its place through substitute
validation — but the concentration argument for building it was wrong,
and that should be said plainly.
