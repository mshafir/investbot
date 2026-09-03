# investbot

An agent that advises on, and executes against, a Charles Schwab portfolio.
It inspects positions, measures drift from a target allocation, finds
tax-loss harvests, sees through funds to issuer-level exposure, backtests
rebalancing policies on dividend-adjusted history, and places orders --
but only orders you wrote down and read back first.

**Schwab is the reference connector.** Everything that knows Schwab's wire
format lives under `src/investbot/brokers/schwab/`, behind one `Broker`
interface that the strategies, the ledger, the tax logic and the execution
pipeline talk to. Another brokerage is a connector package, not a rewrite;
see [docs/CONNECTORS.md](docs/CONNECTORS.md). Schwab's asset-type
vocabulary is kept as investbot's, and its CSV exports are the only source
of lot-level basis, so a second connector brings its own importers.

**Not investment advice.** It is a tool that does arithmetic on your
account and puts the result in front of you. Every trade it places is one
you typed into a file. Read [docs/SAFETY.md](docs/SAFETY.md) before you
arm it.

## What it will not do

Read these first; they are the limits that shape everything else.

- **No unattended operation.** Schwab refresh tokens expire in exactly
  7 days and renewing one needs an interactive login. Nothing here can run
  for a week without you.
- **No paper trading.** Schwab does not offer it. The first real order
  this system places is the only untested line in it; `previewOrder`
  validates everything up to that line.
- **No bulk execution.** `investbot execute` shows what the rebalancing
  strategy *would* do and cannot place anything. Only `investbot place`
  can reach `/orders`, and it reads a file you wrote.
- **No market orders.** Every order is a limit order, priced at the touch
  and spread-guarded. There is no code path that sends `MARKET`.
- **No cost-basis estimation.** Tax-loss harvest candidates appear only
  when the reconstructed lot count reconciles exactly against Schwab's
  live count. Anything less is reported as a gap, never guessed.

## Quickstart

You need Python 3.12, [uv](https://docs.astral.sh/uv/), and a Schwab
developer app with the Accounts and Trading entitlement. Market Data
(quotes) is a separate entitlement and is needed to place orders.

```bash
git clone <this repo> && cd investbot
uv sync
uv run investbot init          # copies the example configs into place
```

`init` creates four gitignored files from their committed examples:

| file | what it is |
|---|---|
| `.env` | your Schwab app key, secret, callback URL, and the contact address EDGAR requires |
| `portfolio.toml` | your asset classes, targets, symbol mapping, and goals |
| `risk.toml` | the trading limits: allowlist, order caps, spread guard, master switch |
| `orders.toml` | the orders to place -- empty until you write some |

Then:

```bash
uv run investbot auth          # one-time browser login; token lasts 7 days
uv run investbot positions     # confirm it can see your accounts
uv run investbot drift         # how far each class is from target
uv run investbot doctor        # portfolio.toml and risk.toml agree; nothing is stale
```

Edit `portfolio.toml` to describe what you actually intend. The example
targets are illustrative and the goals are examples of the shape. Run
`doctor` after every edit to either file; it exits non-zero on a
cross-file mistake, so it can also run from cron.

## The commands

**Inspect** -- read-only, no entitlements beyond Accounts:

```
positions   balances   allocation   drift   expenses   quotes
sector-exposure   lookthrough   overlap   substitutes
```

**Tax** -- reads a local ledger you populate from Schwab's CSV exports:

```
import-transactions   import-positions   import-lots   import-realized
sync   lots   harvest   gains   ledger-export
```

The ledger is the only persistent state. Tax lots cannot be re-derived
from the API, so `data/` holds a SQLite file and is gitignored. Run
`investbot sync` before trusting any tax figure.

**Plan and trade:**

```
goals      the soft rules, printed for whoever is translating a plan
plan       sequence harvest, rebalance and deployment into one safe plan
execute    what the rebalancer would do. Reporting only; cannot place.
place      place the orders in orders.toml. Dry-run unless --live.
orders     recent orders as Schwab records them
```

**Backtest:**

```
backtest   compare rebalancing triggers over dividend-adjusted history
```

## How a trade happens

```
investbot plan  -->  you read it, and the goals  -->  orders.toml  -->  investbot place --live
   (mechanical)         (judgment)                   (written down)        (gated, one POST each)
```

The middle step is deliberate and stays manual. `plan` is a referee: it
sequences harvesting, rebalancing and cash deployment so they do not
undercut each other -- the rebalancer will otherwise buy back a symbol the
harvester just sold at a loss. But `plan` has no notion of "that trim
realises a gain to fix noise" or "new international money should go to the
fund we are growing, not the one we are winding down." Those are goals,
declared in `portfolio.toml`, and applying them is the job of whoever
turns the plan into `orders.toml`. See [docs/JUDGMENT.md](docs/JUDGMENT.md).

Then `place` runs every order through the gate described in
[docs/SAFETY.md](docs/SAFETY.md) and, if armed, POSTs each one exactly
once.

## Using it with an agent

The repo ships an MCP server (`investbot.mcp_server`) exposing the
read-only surface -- positions, drift, harvest candidates, look-through,
backtests. It deliberately does **not** expose `place`, and a test
asserts it never passes `live=True`. An agent can inspect, plan, and draft
`orders.toml`; a person runs the armed command. `CLAUDE.md` is written for
that agent and is the densest description of the invariants in the repo.

## Things that will bite you

Learned against the live APIs. Do not re-derive these.

- **`yf.download` defaults to `period="1mo"`.** Always pass
  `period="max"` or you silently backtest on ~24 rows.
- **Schwab price history is split-adjusted but not dividend-adjusted.**
  Use yfinance for total return.
- **`quote.quoteTime` is epoch milliseconds**, and it records when the
  quote last *changed*, not when the market was last heard from. A thin
  fund reads as stale for being quiet.
- **ETFs report as `assetType: COLLECTIVE_INVESTMENT`.** There is no
  `ETF` on the wire.
- **The API's fixed-income cost basis is unusable** -- quantity in $1,000
  units, price per $100 face. The real basis comes from the positions
  export.
- **Money market funds return 0.0% in every price source.** Their return
  is distributions. They are modelled as cash accruing a declared yield.
- **`markets.isOpen` means "today is a trading day"**, not "open right
  now."

## Upstream dependencies to know about

- **yfinance** is an unofficial scraper of Yahoo Finance. It breaks when
  Yahoo changes something and is fixed when someone notices. Backtests and
  fund metadata depend on it; live trading does not.
- **EDGAR** (the `lookthrough`, `overlap` and `sector-exposure` commands)
  requires every request to carry the requester's real contact address in
  its `User-Agent`, per SEC policy. Set `INVESTBOT_EDGAR_CONTACT` in
  `.env`; the tool refuses to call EDGAR without it rather than sending a
  placeholder. Rate limit is 10 requests/second. Responses are cached
  under `.cache/`.
- **schwab-py** handles OAuth and nothing else here. Everything above it
  is plain `httpx` against Schwab's REST API.

## Testing

```bash
uv run pytest              # offline; never touches the network
uv run pytest -m contract  # live read-only calls; needs a real account
```

The default suite refuses real HTTP everywhere via an autouse fixture, not
just by deselecting the contract tests. Fixtures under `tests/fixtures/`
are anonymised derivatives of real payloads; `scripts/anonymize_fixtures.py`
produces them and `tests/test_fixture_anonymization.py` fails if any real
symbol, CUSIP, share count or dollar amount survives.

Tests marked `local_only` read your private `portfolio.toml` and
`risk.toml` pair and skip on a checkout that has none.

## Skills for an agent

`.claude/skills/` holds four Claude Code skills, one per way a session
with this repo tends to start. Each is a fixed sequence and a fixed output
shape, so what changed stands out and what must not happen does not.

| skill | when it loads | what it holds |
|---|---|---|
| `onboarding-investbot` | a fresh checkout, a new user, or another brokerage | the interview: broker (Schwab, build a connector, or offline only), intent and priorities into `portfolio.toml` and `[[goals]]`, tax facts into `CLAUDE.local.md`, authorisation into `risk.toml`, ledger seeding, `doctor` |
| `briefing-portfolio` | "where do we stand", "what next", the start of any session | the read in a fixed order, the standing notes checked against it, the plan read through the goals, next steps ordered with data freshness first |
| `deploying-cash` | new money to invest | see the cash before sizing (the gate does not check it), size to class deficits through the goals, `orders.toml` with declined trades as comments, dry run, the execution gate |
| `rebalancing-and-harvesting` | drift to correct or losses to harvest | fresh export mandatory, the harvest and rebalance judgment calls, quarantine bookkeeping, the same execution gate |

The execution gate is the same in both trading skills and is stated in
`CLAUDE.md`: an agent drafts and dry-runs; placing needs the user to
confirm that dry run in words after seeing it, first order alone, then the
rest. A go-ahead given before the dry run existed does not count.
`tests/test_skills.py` checks each skill's frontmatter and that both
trading skills carry the gate.

## Layout

```
src/investbot/
  brokers/
    protocol.py  the Broker interface and the neutral models it speaks in
    http.py      placed / rejected / ambiguous, from an HTTP status
    fake.py      the in-memory Broker every test runs against
    schwab/      the reference connector: auth.py is the only module that
                 imports schwab-py; transport.py retries GETs and nothing
                 else; parse.py owns the wire format; orders.py sends the
                 one POST; exports.py reads Schwab's CSV exports
  execute.py     the pipeline between a proposal and a Broker. Every stage
                 may only refuse; an ambiguous outcome aborts the run.
  orders.py      ProposedOrder -> PlaceableOrder. Whole shares, LIMIT only.
  market.py      quote-age and market-hours gates over the neutral models
  reconcile.py   same-day duplicate check against the broker's order list
  orderfile.py   orders.toml parser. Refuses anything ambiguous.
  risk.py        the gate every order passes through
  policy.py      portfolio.toml: classes, targets, goals
  rebalance.py   pure strategy; no I/O, no clock
  plan.py        the referee between harvest, rebalance, deploy
  tlh.py         tax-loss harvest candidates and sizing
  washsale.py    the 61-day window, proportional disallowance
  ledger.py      the only module that imports sqlite3
  sync.py        reconcile the ledger against the API
  lookthrough.py issuer-level exposure through funds
  edgar.py       the only module that touches sec.gov
  yahoo.py       the only module that imports yfinance
  mcp_server.py  read-only tools for an agent
  cli/           everything a person types, one module per subsystem
```

## License

MIT. See [LICENSE](LICENSE).
