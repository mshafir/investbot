# investbot: Tax-Lot Ledger & Loss Harvesting

**Date:** 2026-08-23
**Status:** Draft — awaiting review
**Scope:** Subsystem 4

## Context

Tax-loss harvesting was deferred twice, both times blocked on the same
thing: the Schwab Trader API exposes no lot-level data. Positions carry
only `averagePrice`; transactions reach back 60 days. Average cost tells
you a position's total unrealized loss but not which lots are down, so it
cannot drive specific-lot selection.

The user has supplied a browser-exported transaction CSV and will supply
Schwab's lot-detail and realized gain/loss exports. That unblocks the
work — but only if the ledger is honest about which basis it actually
knows.

## The founding decision this reverses

Subsystem 1's spec states: *"investbot itself is stateless: no database,
no dashboard, no background process. Every call reads live state from
Schwab."*

This subsystem introduces persistent state, deliberately. Tax lots are
precisely the data Schwab's API will not return, so they cannot be
re-derived on demand — they must be accumulated. Statelessness remains
the rule for everything reachable from the API; the ledger is the
documented exception.

The ledger is never committed. It holds real holdings, real dates, and
real dollar amounts.

## Constraints

Established by investigation on 2026-08-23, against the supplied CSV
(2026-02-27 → 2026-08-17) and live positions:

- **A 6-month transaction file is sufficient for wash-sale detection**
  and insufficient for cost basis. The wash-sale rule looks only ±30 days
  around a sale, which a 6-month file covers completely. Cost basis needs
  every acquisition since inception.
- **Basis coverage from that file is nil for most of the portfolio**: 0%
  of TIP, ETHO, GLDM, SLV, FXF; 2% of BGRN and SUSC; 28% of SUSL; 37% of
  XLK.
- **Three positions reconcile exactly** — ICLN, NUKZ, GRID — single lots
  bought 2026-05-04/05, matching Schwab's live unrealized P/L to the
  cent. Combined loss $15,592.91, all short-term.
- **BGRN and SUSC reinvest dividends monthly** on a ~4th–7th cadence.
  Every reinvestment is a wash-sale purchase.

## Decisions

| Decision | Choice | Reason |
|---|---|---|
| Storage | SQLite at `data/ledger.db`, gitignored | Atomic upsert; a re-import cannot half-write tax records |
| Money columns | `TEXT`, never `REAL` | SQLite `REAL` is a float. The Decimal rule does not stop at the DB boundary |
| Import model | Idempotent upsert on a natural key | Re-importing an overlapping export must not double-count |
| Basis confidence | Explicit per lot: `exact` / `derived` / `unknown` | The alternative is a confidently wrong basis, which is worse than a gap |
| Harvest candidates | Emitted only at `exact` confidence | Fail closed. A wrong basis is a wrong tax return |
| Execution | None. Reporting only | Per user direction: analyze, don't act |
| Substantially-identical | Never auto-cleared | The IRS has not defined it for ETFs; flag for human judgment |

### Rejected: deriving basis from `averagePrice`

Schwab reports average cost per position, and multiplying by share count
reproduces total unrealized P/L exactly. It is tempting to treat that as
basis. Rejected: average cost cannot identify *which* lots are at a loss,
which is the entire point of specific-lot harvesting. It would produce
recommendations that look precise and select the wrong shares.

### Rejected: auto-detecting substantially-identical securities

Correlation is not the test, and the IRS has issued no ETF guidance. Two
S&P 500 funds from different issuers are widely treated as not
substantially identical, but that is practice, not law. The engine flags;
a human decides.

## Architecture

```
src/investbot/
├── ledger.py     # SQLite store: schema, idempotent upsert, queries
├── imports.py    # CSV adapters -> ledger rows. One adapter per export type
├── washsale.py   # pure: window arithmetic, disallowance, cross-account rule
└── tlh.py        # pure: harvest candidates from lots + quotes + wash status
```

**`ledger.py`** — owns the only `sqlite3` import in the codebase, the way
`auth.py` owns schwab-py. Two tables: `transactions` (raw imported rows,
the audit trail) and `lots` (open tax lots, each carrying its source and
confidence). Money stored as `TEXT`, parsed back through `Decimal`.
Account identifiers stored **last-4 only** — the ledger is a file on
disk that may be read back into a transcript.

**`imports.py`** — one adapter per export shape, each declaring what it
can and cannot establish. The transaction adapter yields `derived` lots
and can leave a symbol at `unknown`. The lot-export adapter yields
`exact` lots. Adapters never guess: an unrecognized column raises rather
than defaulting.

**`washsale.py`** — pure date and quantity arithmetic. The window is
61 days: sale date ±30. Disallowance is proportional to shares
reacquired, not all-or-nothing. Encodes the cross-account rule
(Rev. Rul. 2008-5): a replacement purchase in an IRA permanently
disallows the loss with **no** basis adjustment, unlike a taxable wash
sale where the loss is deferred into the replacement's basis.

**`tlh.py`** — pure. Takes lots, current quotes, and wash-sale status;
returns ranked candidates with loss, holding period, and blockers.
Refuses to emit any candidate whose basis confidence is not `exact`.
Feeds `substitutes.py` for replacement selection.

## Data flow

```
Schwab lot export CSV ─┐
transaction export CSV ─┼─► imports.py ─► ledger.py (SQLite)
                        │                      │
                        │                      ▼
       live positions ──┴──────────────► tlh.harvest_candidates()
                                               │
                                    washsale.evaluate() per candidate
                                               │
                                               ▼
                                  ranked candidates + blockers
```

## Reporting, not trading

No code in this subsystem places or previews an order. `execute.py`
remains the only module that may POST, and nothing here calls it.
Harvest candidates are output; acting on them is a separate decision and
a later subsystem.

## Error handling

- **Unknown basis is reported, never estimated.** A position with no
  usable lot data appears in output as insufficient-basis with its reason.
- **Unrecognized CSV columns raise.** A silently mis-parsed cost basis is
  a wrong tax return.
- **Ambiguous wash-sale status blocks the candidate.** Consistent with
  the repo's fail-closed rule.

## Testing

- `washsale.py`: exhaustive unit tests — exact 30-day boundaries on both
  sides, partial disallowance, DRIP-sized reacquisitions, the IRA
  permanent-disallowance case, and same-day sale-and-repurchase.
- `ledger.py`: idempotent re-import of an overlapping export leaves row
  counts unchanged; money round-trips through `Decimal` without loss.
- `imports.py`: tested against a fixture derived from the real CSV,
  anonymized by the existing `scripts/anonymize_fixtures.py` conventions.
- `tlh.py`: a candidate with `derived` or `unknown` basis is never
  emitted — verified by deliberately breaking the guard.
- No test in the default suite touches the network or a real ledger.

### New boundary tests

Added to `tests/test_boundaries.py`:

- `sqlite3` is imported only in `ledger.py`.
- No ledger money column is declared `REAL`.
- No full account number reaches the ledger schema or its writes.
- `tlh.py` contains no order-placement call.

## Out of scope

Executing harvest trades, replacement-purchase automation, carryforward
tracking across tax years, state tax treatment, and wash-sale matching
against accounts held outside Schwab.

## Risks

| Risk | Mitigation |
|---|---|
| Schwab changes its export column names | Adapters raise on unrecognized columns rather than defaulting |
| Ledger drifts from reality after untracked trades | Reconcile lot totals against live positions; report mismatch |
| A confidently wrong basis drives a real sale | Candidates require `exact` confidence; guard verified by breaking it |
| Ledger committed by accident | `data/` gitignored as a directory, plus a boundary test |
| Wash sale via an account investbot cannot see | Documented limitation; output states the scope it checked |
