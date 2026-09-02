# investbot: Event-Driven Risk Sleeve (Merger Arb + Forced Sellers)

**Date:** 2026-08-25
**Status:** PARKED — not approved for build. Preconditions unmet; see below.
**Scope:** Subsystem 7 (proposed)

## Context

Every subsystem so far manages *beta*: allocate to classes, rebalance to
targets, harvest losses, sequence the two. None of it tries to earn a
return the index does not already offer, and the 2026-08-25 account read
showed why that was the right order — the portfolio is at target on every
class, so the rebalancer has nothing left to do.

This document describes the first strategy that would attempt an actual
excess return, and records why it is being parked rather than built.

The premise is narrow and worth stating precisely: **the only durable
edge available at this account's size is being too small to matter.**
Strategies that work at $10bn have been arbitraged away. Strategies
constrained to sub-$500M situations have not, because no institution can
fit into them. Both candidates here are chosen for that property, not
because the underlying anomaly is undiscovered.

## Why this is parked

From the 2026-08-25 API read, the portfolio was almost entirely in the
taxable account -- the Roth held well under 1% and the traditional IRA
was empty:

| Account | Registration | Share |
|---|---|---|
| taxable | taxable | ~99.5% |
| Roth | roth | ~0.5% (all cash) |
| traditional IRA | traditional_ira | — |

Both strategies here produce **short-term capital gains**, taxed at
ordinary rates. With effectively no tax-deferred space, a 7% gross
merger-arb return nets roughly 4.1% at a ~41% federal marginal rate
before state tax — below the 4.625% Treasury already held in
`govt_bonds`. The strategy can be executed correctly and still lose to
the risk-free asset it is funded from.

That is a tax problem, not a strategy problem, and it has a fix.

### The precondition: a loss factory

Short-term capital losses offset short-term capital gains first. The
proposed ETF-level loss-harvesting program (systematic pre-vetted
substitutes for every holding) is therefore not merely adjacent to this
subsystem — it is what makes it viable. Losses manufactured on the beta
side pay the tax bill on the alpha side.

This yields the sizing rule that governs the whole sleeve:

> **Size the risk sleeve so its expected annual short-term gain does not
> exceed the loss program's demonstrated annual loss production.**

At a demonstrated $15,000/yr of harvested losses and a 7% expected gross
return, the sleeve caps at roughly $215,000. At $5,000/yr of losses it
caps near $70,000. The number is *measured*, never assumed — which means
the loss program must run for a full year and produce a real figure
before this subsystem may be sized at all.

**Build preconditions, all three required:**

1. The ETF loss-harvesting program has run ≥12 months and has a measured
   annual loss production figure.
2. That figure supports a sleeve of at least $50,000 — below which the
   position count cannot reach the 20–40 needed for deal-break base
   rates to express, and the strategy is a coin flip rather than a
   premium.
3. A survivorship-bias-free price source is available (see Data, below).

Meeting precondition 1 also removes the objection outright: while losses
cover the gains, the sleeve's after-tax return equals its pre-tax return.

## The two strategies

### A. Merger arbitrage, cash deals only

**Mechanism.** On announcement of a definitive agreement, the target
trades below the deal price. The gap is compensation for bearing the risk
the deal breaks. Historical break rates run roughly 5–8% for announced
US deals with signed agreements; a break typically returns the target to
its unaffected price, a −20% to −40% move.

**This is a risk premium, not a mispricing.** Nobody is leaving money on
the table. The only place a genuine edge could exist is in estimating
P(break) better than the consensus — specifically on regulatory risk,
which is assessed by reading documents rather than by modeling prices.
That is the claim this subsystem would test, and it is unproven.

**Why cash deals only.** Stock-for-stock deals require shorting the
acquirer to isolate the spread. `risk.toml` sets `allow_short = false`
and that stays. Cash deals also have a clean, single-number payoff, which
makes the expected-value math auditable. This constraint cuts the
universe by roughly half and is worth it.

**Universe.** US targets, definitive agreement signed, deal value under
$500M, target price above $2. The size cap is the edge, not a
convenience — it is the band institutions cannot enter.

**The extraction job.** For each deal, read the merger agreement and
pull structured fields:

| Field | Why it matters |
|---|---|
| Consideration per share | The payoff numerator |
| Outside / drop-dead date | Bounds the annualization |
| Termination fees, both directions | Reverse fee size signals buyer's own confidence |
| Financing condition present? | The single largest break predictor |
| Buyer type (strategic / PE / foreign) | PE and foreign buyers break more often |
| Required approvals (HSR, CFIUS, FCC, state, sector) | The regulatory tail |
| MAC clause carve-outs | How easily the buyer can walk |
| Shareholder vote required? | Adds a discrete failure point |
| Go-shop period | A competing bid is upside, not risk |

Sources are SEC filings, all free: 8-K Item 1.01 for the announcement,
DEFM14A for the proxy, SC 14D9 for tender offers, S-4 where stock is
involved.

**The scored output** is expected annualized return:

```
E[return] = P(close) × spread − P(break) × break_loss
annualized over expected days to close
```

with `P(break)` built from the extracted fields against published base
rates, never from a freeform model opinion.

### B. Spin-offs and forced sellers

**Mechanism.** When a company spins off a subsidiary, index funds holding
the parent receive shares of an entity that frequently does not qualify
for the index they track — wrong market cap, wrong sector, wrong domicile.
They must sell, mechanically and price-insensitively, in a window
concentrated in the first days to weeks. The selling carries no
information. The same mechanism drives index deletions and Russell
reconstitution drops.

**Honest caveat.** The long-run spin-off outperformance literature
(Cusatis, Miles & Woolridge 1993 and successors) has decayed substantially
since publication, and recent studies find much weaker effects. **The
forced-selling mechanism is far more reliable than the multi-year
outperformance claim**, and this subsystem should bet only on the former:
buy into the mechanical selling, not into a thesis about the spinco's
future. Any version of this that drifts toward "we like the business" has
left the edge behind.

**Entry timing.** After the forced selling has run, not before —
typically the first one to three months post-spin. Before that you are
the marginal buyer against an unknown volume of remaining supply.

**The extraction job.** Read the Form 10 / 10-12B registration statement:

| Field | Why it matters |
|---|---|
| Shares distributed & distribution ratio | Sizes the forced supply |
| Parent's index memberships | Predicts which funds must sell |
| Spinco's expected index eligibility | Predicts whether they must |
| Debt pushed down to spinco | The most common way a spin is a dumping |
| Management incentive plan / option strikes | Heavy grants at spin signal expected upside |
| Segment financials, pro forma | Whether the standalone entity is viable |

**Adjacent, same machinery:** S&P and FTSE Russell publish index changes
in advance as free press releases. Russell's June reconstitution is the
largest single forced-selling event of the year and is fully telegraphed.

## Where Claude is actually the engine

Both strategies reduce to the same shape: *a public document nobody reads
contains fields that determine a price, and reading a few hundred of them
per year by hand is infeasible.* That is a document-extraction problem,
which is a real capability, as distinct from price prediction, which is
not.

**Design rule: extraction is a separate, cached, auditable step.** A
filing is fetched, extracted into typed fields, and stored with its source
URL, accession number, and extraction date. Scoring reads the stored
fields. A recommendation must always be traceable to the document text
that produced it.

**Confidence gating, mirroring the ledger's basis confidence.** Extraction
records `exact` / `derived` / `unknown` per field. A deal whose regulatory
requirements cannot be established is **reported as a gap, never scored**
— the same rule that makes `harvest` emit candidates only at `exact`
basis. A confidently wrong break probability is worse than a deal you
skipped.

## Architecture

New modules, preserving the existing boundary discipline:

| Module | Responsibility | Boundary rule |
|---|---|---|
| `edgar.py` | The only module that touches SEC EDGAR | As `auth.py` owns schwab-py and `yahoo.py` owns yfinance |
| `filings.py` | Filing text → typed fields, cached with provenance | The only module that calls a model |
| `events.py` | `DealEvent`, `SpinEvent` — pure dataclasses, Decimal money | No I/O, mirrors `state.py` |
| `deals.py` | Merger spread math, break probability, expected value | Pure |
| `spins.py` | Forced-seller candidate detection and timing | Pure |
| `sleeve.py` | Sleeve budget, position sizing, diversification floor | Pure |

EDGAR requires a `User-Agent` header carrying contact information; that
belongs in `edgar.py` and nowhere else. EDGAR needs no API key.

The pure/impure split is the same one that already works here: `deals.py`
and `spins.py` take extracted events and produce scored candidates, with
no network and no clock, so the same functions serve both the paper-trade
recorder and any future live path.

### Risk gate additions

New `risk.toml` keys, all defaulting to the restrictive value:

```toml
[risk_sleeve]
enabled = false
max_sleeve_pct = "0.00"      # fraction of total portfolio
max_single_event_pct = "0.05" # fraction OF THE SLEEVE, not the portfolio
min_concurrent_positions = 20 # below this, base rates cannot express
max_spread_bp = 100           # merger targets are illiquid; wider than the 25bp beta limit
allowed_event_types = []
```

Two deliberate notes. `max_single_event_pct` is a fraction of the sleeve
so that shrinking the sleeve automatically shrinks every position.
`max_spread_bp` is knowingly looser than the portfolio-wide 25bp — small
merger targets do not trade at 25bp and pretending otherwise means an
empty universe. That is a real cost accepted with open eyes, not an
oversight.

`allow_short` and `allow_options` stay `false`. Neither strategy needs
them.

### Sleeve funding

The sleeve comes **out of the 16% `thematic` budget, never on top of it.**
`portfolio.toml` correctly identifies thematic as "the sleeve whose SIZE
is the risk"; adding speculative exposure alongside it makes that cap
meaningless. A 5% risk sleeve means thematic drops to 11%.

## Data: the problem that gates everything

**yfinance cannot backtest either strategy.** It is survivorship-biased —
acquired and delisted companies simply vanish. For merger arb the
successful outcome *is* a delisting, so a yfinance backtest would show
only the deals that broke. It would be worse than no backtest, because it
would look like one.

Options, in order of preference:

1. **Forward paper-trade for 12 months.** Record every candidate, its
   score, and its realized outcome, with no capital at risk. Cheap,
   honest, and produces exactly the P(break) calibration the strategy
   depends on. Slow, which is fine — this is parked anyway.
2. A survivorship-free commercial source (Sharadar via Nasdaq Data Link,
   Polygon) at a few hundred dollars a year.
3. CRSP. Correct and unaffordable outside an academic license.

**Recommendation: option 1.** Building a clean historical merger dataset
would cost more effort than the strategy earns at this size, and a
forward record cannot be overfit — which for a strategy whose entire
claim is "we estimate break risk well" is the only evidence worth having.

## Boundary tests

Following `tests/test_boundaries.py` precedent:

- Only `edgar.py` may import the EDGAR client or reference `sec.gov`.
- Only `filings.py` may call a model.
- No module in the event path may import `execute.py`. This subsystem
  reports; acting on a candidate stays a separate deliberate decision, as
  with `tlh.py`.
- No scored candidate may be emitted with an `unknown`-confidence field
  in its break-probability inputs.
- Every stored extraction must carry a source URL and accession number;
  a record without provenance fails.
- Sleeve positions must respect `max_sleeve_pct` in aggregate, asserted
  against a portfolio state, not per order.
- Money in `events.py` is `Decimal`. The float boundary is the scoring
  statistics only, as with `metrics.py`.

## Out of scope

- Stock-for-stock and collar deals (needs shorting).
- Options-based expressions of either strategy.
- Rumor-stage or unsolicited-offer situations. Definitive agreements only.
- Any live order path. This subsystem reports and paper-trades.
- Bankruptcy/post-reorg equity distributions. Same forced-seller
  mechanism, materially different diligence; a separate document if ever.
- Sentiment or news-tone signals of any kind. Explicitly rejected: the
  edge claimed here is document extraction, and mixing in a signal with
  no edge mechanism would make the results uninterpretable.

## Risks

| Risk | Mitigation |
|---|---|
| Break-rate tail is fat and correlated (credit stress breaks many deals at once) | Minimum 20 concurrent positions; sleeve capped as a fraction of portfolio; funded from thematic so total speculative exposure is unchanged |
| The regulatory-risk edge does not exist | 12-month paper trade before any capital. Negative result is a valid and cheap outcome |
| Short-term gains outrun loss production | Sizing rule is bound to *measured* loss production, re-checked annually |
| Extraction errors on a document produce a confident wrong score | Confidence gating; every field traceable to source; unknown fields block scoring |
| Illiquidity on exit if a deal breaks | Position sizes are ~$2–4k; market impact is negligible at that size |
| Strategy creep into discretionary stock picking | The spin-off rule is explicitly "buy the forced selling, not the thesis" |
| Time cost exceeds the return | Sleeve at $75k earning 7% is ~$5,250/yr gross. If it takes meaningful ongoing manual attention, it is not worth doing — automation must be near-total or this stays parked |

That last risk deserves emphasis. At the sleeve sizes this account can
justify, the absolute dollars are small. The strategy is only worth
building if it runs itself, and the honest comparison is not against zero
but against spending the same effort on the loss-harvesting program,
which is lower-variance and compounds against a much larger base.

## Revisit trigger

Reopen this document when **any** of the following becomes true:

- The loss program reports ≥$15,000/yr of realized harvested losses.
- Tax-deferred space exceeds ~$150,000 (an old 401(k) rollover would do
  it), which removes the tax objection entirely and makes this the
  natural inhabitant of that account.
- The beta-side work is complete and there is nothing higher-value left.
