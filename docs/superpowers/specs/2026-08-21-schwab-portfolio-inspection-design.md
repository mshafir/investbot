# investbot: Schwab Connection & Portfolio Inspection

**Date:** 2026-08-21
**Status:** Approved
**Scope:** Subsystem 1 of 3

## Context

investbot is an agent that advises and executes on a Charles Schwab
investment portfolio. The full idea decomposes into three subsystems:

1. **Schwab connection + portfolio inspection** (read-only) — this spec
2. **Strategy definition + backtesting** (offline, historical data)
3. **Order execution** (writes, real money)

Subsystems 2 and 3 both sit on top of 1, so 1 ships first as its own
cycle. This spec designs 1 and pre-cuts the seams that 2 and 3 need.

## Shape

A Python library with an MCP server on top. Claude queries the
portfolio conversationally in this repo; the library stays importable
for scripts and backtests later.

Strategies run on a schedule via Claude Code scheduled agents, not via
a daemon. investbot itself is stateless: no database, no dashboard, no
background process. Every call reads live state from Schwab.

## Constraints

Two Schwab API facts drive the design:

- Access tokens expire after **30 minutes**. Refresh is automatic.
- Refresh tokens expire after **exactly 7 days** and cannot be
  extended. Renewal requires an interactive browser login.

A fully unattended agent is therefore impossible. Scheduled runs will
break weekly, and the design must make that failure loud, early, and
cheap to fix rather than silent.

## Decisions

| Decision | Choice | Reason |
|---|---|---|
| Execution model | Guardrailed auto-execute (subsystem 3) | Strategies act unattended, but every order passes a declarative risk gate |
| Re-auth | Proactive: warn ~36h early, refuse loudly | Never half-execute a rebalance on a dead token |
| Schwab client | Hybrid — schwab-py for auth only | OAuth bugs are the expensive kind; endpoints are cheap to own |
| Money type | `Decimal`, never `float` | Float arithmetic silently corrupts P/L and share math |
| Python | 3.12, managed by uv | schwab-py requires >=3.10; 3.14 wheel coverage unverified |

### Rejected: automated browser login

Scripting the Schwab login with stored credentials would make re-auth
unattended. Rejected because it requires storing a password and 2FA
seed on disk, breaks on any login-flow change, and likely violates
Schwab's terms. The blast radius of a bug is the brokerage account.

## Architecture

```
investbot/
├── pyproject.toml            # uv-managed, src layout, Python 3.12
├── .env.example              # app key/secret template
├── risk.toml                 # declarative trading limits
└── src/investbot/
    ├── config.py             # settings: credentials, paths, risk limits
    ├── auth.py               # schwab-py wrapper — ONLY file importing it
    ├── client.py             # typed methods over Schwab REST endpoints
    ├── models.py             # Position, Balance, Quote, Order, Transaction
    ├── analytics.py          # pure: allocation, concentration, movers
    ├── risk.py               # RiskGate.evaluate() — ships now, unwired
    ├── cli.py                # investbot auth | token | positions | ...
    └── mcp_server.py         # MCP tools for Claude
```

### Components

**`config.py`** — pydantic-settings. Reads `SCHWAB_APP_KEY`,
`SCHWAB_APP_SECRET`, `SCHWAB_CALLBACK_URL` (default
`https://127.0.0.1:8182`), `INVESTBOT_TOKEN_PATH` (default
`~/.investbot/token.json`). Loads risk limits from `risk.toml`.

**`auth.py`** — the isolation boundary that makes the hybrid choice
pay off. The only module that knows schwab-py exists. Exposes an
authorized session and a `TokenStatus` (created-at, age, expires-at,
seconds remaining) derived from schwab-py's `token_age`.
`ensure_fresh()` raises `TokenExpiredError` rather than letting a dead
token reach live strategy logic. Replacing schwab-py later means
rewriting one file.

**`client.py`** — owns every HTTP call and every error: retries,
rate-limit backoff, and mapping Schwab error shapes to our exceptions.
Returns models, never raw JSON, so schwab-py response formats never
leak into strategy code.

Methods: `get_accounts`, `get_positions`, `get_balances`,
`get_quotes`, `get_orders`, `get_transactions`.

**`models.py`** — Pydantic models with money as `Decimal`.

**`analytics.py`** — allocation by symbol and by asset type,
concentration, largest movers, cash drag. Pure functions over models,
zero I/O.

Allocation is limited to fields Schwab actually returns. Positions
carry `assetType` (equity, option, mutual fund, ...) but **not
sector**; sector-level allocation would require an external data
source and is out of scope for v1.

**`risk.py`** — `RiskGate.evaluate(order, portfolio) -> Allowed |
Refused(reasons)`. Limits declared in `risk.toml`: symbol allowlist,
max dollars per order, max percent per position, daily order cap, and
flags for options/margin/shorts (all disabled by default).

Ships in v1 deliberately unused — no order-placement code exists
anywhere in v1, so there is nothing yet for it to gate. It is the
component whose bugs cost real money, so it is built and exhaustively
tested before anything can be wired to an order endpoint. Building the
brake before the accelerator.

**`cli.py`** — `auth`, `token`, `positions`, `balances`, `quotes`,
`orders`, `transactions`.

**`mcp_server.py`** — MCP tools mirroring client and analytics,
registered in this repo's `.mcp.json`.

## Data flow

```
Claude (chat or scheduled)
   ↓ MCP tool call
auth.ensure_fresh() ──► TokenExpiredError → abort loudly, notify
   ↓ ok
client.get_positions() ──► Schwab Trader API
   ↓ parse
models.Position[] ──► analytics.allocation()
   ↓
structured result → Claude
```

Two properties this guarantees: the token check runs **before** any
strategy logic, so an expired token cannot produce a partial run; and
nothing persists between calls, which is what lets the daemon and
database drop out of the design entirely.

## Re-authorization workflow

- `investbot token` — prints token age, expiry, seconds remaining.
- `investbot auth` — runs the browser login flow, resets the 7-day clock.
- A Claude Code scheduled agent calls the `token_status` MCP tool daily
  and pushes a reminder starting ~36h before expiry. No daemon.
- Any strategy run with an expired token aborts before acting.

## Secrets & security

- App key and secret in a gitignored `.env`; `.env.example` committed.
- Token file at `~/.investbot/token.json`, mode `0600`, **outside the
  repo** so it cannot be committed, matched by a glob, or pulled into a
  context window.
- Callback bound to `127.0.0.1` only. Schwab requires HTTPS; schwab-py
  serves it self-signed locally.
- **Account numbers redacted to last-4 in every CLI, log, and MCP
  output.** Schwab's API takes hashed account IDs for calls, but plain
  numbers appear in some response bodies, and MCP responses land in
  Claude transcripts.
- Tokens are never logged.

## Error handling

Hierarchy: `InvestbotError` → `AuthError` (`TokenExpiredError`,
`TokenMissingError`) / `APIError` (`RateLimitError`,
`SchwabServerError`) / `ParseError`.

- **Retry only idempotent GETs**, exponential backoff on 429/5xx,
  capped. Nothing that could later become a write is blind-retried.
- **Fail closed.** Unparseable or unexpected responses raise. A
  confidently wrong number is worse than an error.
- MCP tools return structured error payloads so Claude sees why a call
  failed instead of an empty result it might reason over.

## Testing

Test-driven throughout.

- `analytics.py` and `risk.py`: exhaustive unit tests including zero
  positions, negative cash, fractional shares, and options positions
  appearing in equity-only calculations.
- `client.py`: tested against committed fixture JSON. **No test in the
  default suite touches the network.**
- An opt-in contract test, excluded from the default run, makes live
  read-only calls and asserts fixtures still match reality. This is the
  tripwire for Schwab API drift and for schwab-py going stale — the one
  real risk the hybrid approach carries.
- No test ever places an order.

## Out of scope for v1

Order placement, strategies, backtesting, streaming quotes, options
chains, and any persistence. Seams are pre-cut: `place_order` lands in
`client.py` gated by the already-tested `risk.py`; backtests import
`analytics.py` directly.

## Risks

| Risk | Mitigation |
|---|---|
| schwab-py unmaintained (last release 2025-06) | Confined to `auth.py`; contract test detects drift; rewriting is one file |
| Schwab API response shape changes | Fail closed on parse; contract test catches it |
| Account numbers leaking into transcripts | Redaction applied at every output boundary |
| Weekly token expiry breaking scheduled runs | Proactive reminder + hard abort before any action |
