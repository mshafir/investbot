# Broker Seam and Post-Seam Roadmap — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Put every Schwab-specific line behind one `Broker` interface a contributor can implement, then build the four approved roadmap items against that interface, then ship `investbot doctor`.

**Architecture:** Four phases, strictly in order. (1) Split the 1,547-line `cli.py` into a `cli/` package so the seam diff is reviewable. (2) Introduce `brokers/` with a `Broker` Protocol, neutral models, a `SchwabBroker` built from the moved code, and a `FakeBroker` that becomes the test suite's only broker. (3) Fill tracking, ledger staleness guard, audit reader and multi-account execution, each written against `Broker`. (4) `investbot doctor`, which validates a user's private config pair. Every task is TDD; every commit is green.

**Tech Stack:** Python 3.12, pydantic 2, typer, httpx, sqlite3 (ledger only), pytest. `uv` for everything.

**Spec:** `docs/superpowers/specs/2026-09-02-broker-seam-design.md` — read it first; the plan argues from it.

**Status (2026-09-02):** All four phases are built and committed on
`main`; the offline suite and the live read-only contract suite both pass.
Deviations from the text below, each recorded in its commit message:

- Task 3.1's test expects `ParseError` from a full account number, the
  ledger's existing convention, not `ValueError`.
- Task 3.5's `latest_activity` counts reinvestments as activity (they add
  shares) and treats an export dated the same day as a fill as fresh.
- Task 3.6's `audit --reconcile` counts an order that resolved a dangling
  `placing` as audited rather than as `UNAUDITED`.
- Task 3.7 resolves every account before any pipeline runs, so a typo in
  one order's `account` stops the whole file; `--max-orders` decrements
  across accounts and a later account is reported `CAPPED`.
- Task 4.2's `doctor` reads `risk.toml`'s text itself for quarantine
  notes, and treats an unparseable `orders.toml` as a failure.

- `TokenStatus` moved into `protocol.py` in Task 2.1, not 2.8, so the
  Protocol never imported a connector even briefly.
- The conformance suite is `tests/brokers/test_conformance.py`, not
  `conformance.py`: the default collector only picks up `test_*.py`.
- `brokers.authorize(settings, manual=)` and `brokers.AUTH_FLOWS` were
  added so the `auth` command could stop importing the Schwab login flow;
  the spec's "cli never imports brokers.schwab" rule required it.
- The tax arithmetic that lived in `imports.py` (`loss_target_for`,
  `realized_summary`) moved to `tlh.py`; the `import-*` commands' use of
  `brokers/schwab/exports.py` is the one named exception to the caller
  rule, because the exports are Schwab-shaped by decision.
- `quotes` (CLI) and `get_quotes` (MCP) now render the neutral
  `TradableQuote` (bid, ask, mid, spread, time); Schwab's last price and
  day change are no longer surfaced. `parse_quotes` still exists in
  `brokers/schwab/parse.py` for the inspection `Quote` if a caller wants it.

## Global Constraints

Copied from `CLAUDE.md`; every task inherits them.

- Money is `Decimal`, never `float`. JSON is parsed with `parse_float=Decimal`. Never `Decimal(1.5)`.
- schwab-py is imported in exactly one module (after Phase 2: `brokers/schwab/auth.py`).
- Write verbs (`session.post`, `place_order` on a session, `.post(`) exist only under `brokers/`.
- `place_order` in any connector attempts exactly once and contains no loop.
- An `AmbiguousOutcomeError` aborts the whole run. Never place another order after one whose outcome is unknown.
- Two flags arm execution: `execution_enabled` in `risk.toml` and `--live`. MCP tools never pass `live=True`. Only `investbot place` carries `--live`.
- Account numbers and hashes are redacted to last-four at every output boundary.
- Fail closed: an unparseable response raises.
- `portfolio.toml`, `risk.toml`, `orders.toml`, `CLAUDE.local.md` are gitignored; each has a committed `.example.toml`.
- Never commit real portfolio data. Run `uv run python scripts/sweep_private_data.py` before any commit that touches tests or fixtures.
- The default suite (`uv run pytest`) never touches the network; an autouse fixture refuses real HTTP.
- Develop on `main`. Small, green commits. Commit messages say *why*.

## Working conventions for this plan

- **Run the suite after every step that changes code:** `uv run pytest -q`. The last line must read `N passed` with zero failed. The count is stated where it matters.
- **Every `git mv` is its own commit** before any edit to the moved file. A move-then-edit in one commit hides the diff.
- **Tests patch through the `cli` package.** After Phase 1, subcommand modules look shared helpers up at call time as `_cli.<name>` so `monkeypatch.setattr(cli, "<name>", ...)` keeps working without touching nine test files. Helpers used by exactly one module live in that module and its tests patch `cli.<module>.<name>`.
- **The private config pair is present** in this checkout (`portfolio.toml`, `risk.toml`). Tests marked `local_only` run here. Do not edit those files during this plan.

---

## Phase 1 — Split `cli.py`

**File structure after Phase 1:**

```
src/investbot/cli/
  __init__.py     app; _settings, _client, _load_policy, _account_last_four,
                  live_quantities, _live_prices, resolve_prices; every
                  third-party import a test patches; imports the modules below
  auth.py         auth, init, token
  inspect.py      positions, balances, allocation, quotes, drift, expenses, substitutes
  backtest.py     backtest
  lookthrough.py  sector-exposure, lookthrough, overlap, _portfolio_weights, _resolve_holdings
  tax.py          import-transactions, import-positions, import-realized, import-lots,
                  lots, harvest, gains, ledger-export, sync
  trade.py        place, execute, orders, _execution_inputs, _price_for, _sized
  plan.py         goals, plan, _print_goals
```

`pyproject.toml`'s `investbot = "investbot.cli:app"` keeps working: `investbot.cli` is now a package exposing `app`.

### Task 1.1: Turn `cli.py` into a package with no other change

**Files:**
- Move: `src/investbot/cli.py` → `src/investbot/cli/__init__.py`

**Interfaces:**
- Produces: `investbot.cli` is a package; `investbot.cli.app` unchanged.

- [ ] **Step 1: Confirm the baseline is green**

Run: `uv run pytest -q`
Expected: `829 passed, 1 skipped` (the count at the time of writing; whatever it is, note it — it must not change through Phase 1).

- [ ] **Step 2: Move the file**

```bash
mkdir -p src/investbot/cli
git mv src/investbot/cli.py src/investbot/cli/__init__.py
```

- [ ] **Step 3: Run the suite**

Run: `uv run pytest -q`
Expected: same count as Step 1. Every `from investbot import cli` and `from investbot.cli import app` still resolves because a package `__init__` is the module.

- [ ] **Step 4: Confirm the console script still resolves**

Run: `uv run investbot --help | head -3`
Expected: the usage banner.

- [ ] **Step 5: Commit**

```bash
git commit -m "refactor: cli.py becomes cli/__init__.py, unchanged

First step of splitting a 1,547-line module. A move with no edit, so the
next commits' diffs show only what moved where."
```

### Task 1.2: Extract `cli/auth.py`

**Files:**
- Create: `src/investbot/cli/auth.py`
- Modify: `src/investbot/cli/__init__.py` — remove `auth`, `init`, `token`; add `from . import auth` at the bottom.

**Interfaces:**
- Consumes: `cli.app`, `cli._settings`, `cli.load_settings`, `cli.login`, `cli.login_manual`, `cli.load_client`, `cli.token_status` — all looked up at call time.
- Produces: `investbot.cli.auth` module registering three commands on `cli.app`.

- [ ] **Step 1: Write the test that pins where the commands live**

Create `tests/test_cli_layout.py`:

```python
"""Each CLI subcommand module owns exactly the commands its name says.

The split exists so a change to trading cannot be hidden in a diff of
inspection code. A command drifting between modules undoes that.
"""
import importlib

import pytest


@pytest.mark.parametrize("module,commands", [
    ("auth", {"auth", "init", "token"}),
])
def test_module_registers_exactly_its_commands(module, commands):
    from investbot import cli

    mod = importlib.import_module(f"investbot.cli.{module}")
    registered = {
        c.callback.__name__ for c in cli.app.registered_commands
        if c.callback.__module__ == mod.__name__
    }
    assert registered == commands
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run pytest tests/test_cli_layout.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.cli.auth'`.

- [ ] **Step 3: Create the module**

Cut the three command functions (`auth` at the `@app.command()` above `def auth(`, `init`, `token`) out of `cli/__init__.py` and paste them into a new `src/investbot/cli/auth.py` with this header:

```python
"""Authorising with the broker and preparing a checkout."""
from pathlib import Path

import typer

from investbot import cli as _cli
from investbot.cli import app
from investbot.errors import InvestbotError

# Shared helpers and patched third-party names are looked up on the
# package at call time (_cli.<name>) so tests can monkeypatch them there.
```

Then inside the pasted bodies, rewrite every reference to a shared name as a package lookup:

```bash
sed -i -E 's/\b(_settings|load_settings|login_manual|login|load_client|token_status)\(/_cli.\1(/g' src/investbot/cli/auth.py
```

Check the result by eye: `login_manual(` must have become `_cli.login_manual(` and not `_cli.login_manual(` inside `_cli.login(` — the alternation order above puts `login_manual` before `login` for that reason.

At the bottom of `cli/__init__.py` add:

```python
# Subcommand modules register themselves on `app`. Imported last so every
# shared helper above is defined when they look it up.
from . import auth  # noqa: E402,F401
```

- [ ] **Step 4: Run the layout test and the full suite**

Run: `uv run pytest tests/test_cli_layout.py tests/test_cli_auth.py -v && uv run pytest -q`
Expected: layout PASS; `test_cli_auth.py` PASS (it patches `cli.login` etc., which the module now reads through `_cli`); full count unchanged.

- [ ] **Step 5: Commit**

```bash
git add src/investbot/cli/ tests/test_cli_layout.py
git commit -m "refactor(cli): extract auth, init, token into cli/auth.py"
```

### Task 1.3: Extract `cli/inspect.py`

**Files:**
- Create: `src/investbot/cli/inspect.py`
- Modify: `src/investbot/cli/__init__.py` — remove `positions`, `balances`, `allocation`, `quotes`, `drift`, `expenses`, `substitutes`; add `from . import inspect`.
- Modify: `tests/test_cli_layout.py` — add the row.

**Interfaces:**
- Consumes: `cli._client`, `cli._load_policy`, `cli.profiles`, `cli.find_substitutes`, `cli.load_settings` via `_cli`.

- [ ] **Step 1: Add the layout row**

In `tests/test_cli_layout.py` extend the parametrisation:

```python
    ("inspect", {"positions", "balances", "allocation", "quotes", "drift",
                 "expenses", "substitutes"}),
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run pytest tests/test_cli_layout.py -v`
Expected: the `inspect` case FAILS with `ModuleNotFoundError`.

- [ ] **Step 3: Create the module**

Cut the seven commands into `src/investbot/cli/inspect.py` with this header, keeping whatever imports their bodies need (`allocation_by_symbol`, `cash_drag`, `state_from_account`, `rebalance`, `FOSSIL_PROXY_CAVEAT`, `SUBSTANTIAL_IDENTITY_CAVEAT`, `Decimal`, `typer`):

```python
"""Read-only inspection: what the account holds and how far it has drifted."""
from decimal import Decimal

import typer

from investbot import cli as _cli
from investbot.cli import app
```

Rewrite shared lookups:

```bash
sed -i -E 's/\b(_client|_load_policy|profiles|find_substitutes|load_settings)\(/_cli.\1(/g' src/investbot/cli/inspect.py
```

Add `from . import inspect  # noqa: E402,F401` under the `auth` import in `__init__.py`. Note `inspect` shadows the stdlib module name inside the package only; nothing in `cli/` imports stdlib `inspect`.

- [ ] **Step 4: Run the suite**

Run: `uv run pytest -q`
Expected: count unchanged. `tests/test_cli_read.py` and `tests/test_cli_strategy.py` patch `cli._client`, `cli.profiles`, `cli.find_substitutes` — all read through `_cli` now.

- [ ] **Step 5: Commit**

```bash
git add src/investbot/cli/ tests/test_cli_layout.py
git commit -m "refactor(cli): extract inspection commands into cli/inspect.py"
```

### Task 1.4: Extract `cli/backtest.py`

**Files:**
- Create: `src/investbot/cli/backtest.py`
- Modify: `src/investbot/cli/__init__.py`, `tests/test_cli_layout.py`

- [ ] **Step 1: Add the layout row** `("backtest", {"backtest"}),` and run it to see it fail.

- [ ] **Step 2: Create the module**

Cut `backtest` into `src/investbot/cli/backtest.py`:

```python
"""Compare rebalancing triggers over dividend-adjusted history."""
from decimal import Decimal

import typer

from investbot import cli as _cli
from investbot.cli import app
from investbot import rebalance, simulate
```

```bash
sed -i -E 's/\b(_load_policy|fetch_adjusted_closes|load_settings)\(/_cli.\1(/g' src/investbot/cli/backtest.py
```

Add `from . import backtest  # noqa: E402,F401` to `__init__.py`.

- [ ] **Step 3: Run the suite** — count unchanged.

- [ ] **Step 4: Commit** `git commit -am "refactor(cli): extract backtest into cli/backtest.py"`

### Task 1.5: Extract `cli/lookthrough.py`

**Files:**
- Create: `src/investbot/cli/lookthrough.py`
- Modify: `src/investbot/cli/__init__.py`, `tests/test_cli_layout.py`, `tests/test_cli_lookthrough.py`

**Interfaces:**
- `_portfolio_weights` and `_resolve_holdings` move WITH the commands; they are used by nothing else. Their test patches move to `cli.lookthrough._resolve_holdings`.

- [ ] **Step 1: Add the layout row** `("lookthrough", {"sector_exposure_command", "lookthrough", "overlap"}),` and see it fail.

- [ ] **Step 2: Move the three tests' patches**

In `tests/test_cli_lookthrough.py`, every `monkeypatch.setattr(cli, "_resolve_holdings", ...)` becomes `monkeypatch.setattr(cli.lookthrough, "_resolve_holdings", ...)`.

- [ ] **Step 3: Create the module**

Cut `sector_exposure_command`, `_portfolio_weights`, `_resolve_holdings`, `lookthrough`, `overlap` into `src/investbot/cli/lookthrough.py`:

```python
"""Issuer-level exposure through every fund, via EDGAR N-PORT filings."""
from decimal import Decimal

import typer

from investbot import cli as _cli
from investbot.cli import app
from investbot import edgar
from investbot import lookthrough as lookthrough_
from investbot.lookthrough import SUBSTANTIAL_IDENTITY_CAVEAT
```

```bash
sed -i -E 's/\b(_client|_load_policy|load_settings)\(/_cli.\1(/g' src/investbot/cli/lookthrough.py
```

`_resolve_holdings` and `_portfolio_weights` are called by bare name inside the module — leave those.

Add `from . import lookthrough  # noqa: E402,F401`.

- [ ] **Step 4: Run the suite** — count unchanged.

- [ ] **Step 5: Commit** `git commit -am "refactor(cli): extract look-through commands into cli/lookthrough.py"`

### Task 1.6: Extract `cli/tax.py`

**Files:**
- Create: `src/investbot/cli/tax.py`
- Modify: `src/investbot/cli/__init__.py`, `tests/test_cli_layout.py`

**Interfaces:**
- `_account_last_four`, `live_quantities`, `_live_prices`, `resolve_prices` STAY in `__init__.py`: `plan` uses them too and two tests import them from the package.

- [ ] **Step 1: Add the layout row** `("tax", {"import_transactions", "lots", "harvest", "ledger_export", "import_positions", "import_realized", "import_lots", "gains", "sync"}),` and see it fail.

- [ ] **Step 2: Create the module**

Cut the nine commands into `src/investbot/cli/tax.py`:

```python
"""The tax-lot ledger: importing exports, harvesting, and syncing."""
import datetime as _dt
from decimal import Decimal
from pathlib import Path

import typer

from investbot import cli as _cli
from investbot.cli import app
from investbot.ledger import DEFAULT_LEDGER_PATH, GRANULARITY_POSITION, Ledger
from investbot.imports import (
    derive_lots,
    infer_account,
    infer_account_from_file,
    loss_target_for,
    parse_lot_details_csv,
    parse_positions_csv,
    parse_realized_csv,
    parse_transactions_csv,
    position_lots,
    realized_summary,
)
from investbot.sync import apply_trade, realize_sale, reconcile_lots, trades_from_transactions
from investbot.tlh import harvest_candidates, offset_plan, size_harvest
from pydantic import ValidationError
```

These are the names the nine bodies use today (copied from the import block at the top of `__init__.py`). Leave `loss_target_for`, `realized_summary`, `harvest_candidates`, `size_harvest` imported in `__init__.py` as well until Task 1.8 moves `plan`, which also uses them; then remove whatever `__init__.py` no longer references (`ruff check --select F401 src/investbot/cli/__init__.py` lists them).

```bash
sed -i -E 's/\b(_client|_load_policy|_account_last_four|live_quantities|_live_prices|resolve_prices|load_settings)\(/_cli.\1(/g' src/investbot/cli/tax.py
```

Add `from . import tax  # noqa: E402,F401`.

- [ ] **Step 3: Run the suite** — count unchanged. `tests/test_cli_harvest.py` and `tests/test_cli_live_quantities.py` patch `cli._client` and `cli._load_policy` — read via `_cli`.

- [ ] **Step 4: Commit** `git commit -am "refactor(cli): extract ledger and tax commands into cli/tax.py"`

### Task 1.7: Extract `cli/trade.py`

**Files:**
- Create: `src/investbot/cli/trade.py`
- Modify: `src/investbot/cli/__init__.py`, `tests/test_cli_layout.py`, `tests/test_cli_execute.py`, `tests/test_cli_place.py`

**Interfaces:**
- `_execution_inputs`, `_price_for`, `_sized` move WITH the commands. The two tests that patch `cli._execution_inputs` now patch `cli.trade._execution_inputs`.
- `execute_orders`, `load_limits` stay importable on the package (tests patch them there) and are called as `_cli.execute_orders`, `_cli.load_limits`.

- [ ] **Step 1: Add the layout row** `("trade", {"place", "execute", "orders"}),` and see it fail.

- [ ] **Step 2: Move the patches**

In `tests/test_cli_execute.py` and `tests/test_cli_place.py`: `monkeypatch.setattr(cli, "_execution_inputs", ...)` → `monkeypatch.setattr(cli.trade, "_execution_inputs", ...)`.

- [ ] **Step 3: Create the module**

Cut `_execution_inputs`, `_price_for`, `_sized`, `place`, `execute`, `orders` into `src/investbot/cli/trade.py`:

```python
"""Placing orders. `place` is the only command that can reach /orders."""
import datetime as _dt
import tomllib
from decimal import Decimal
from pathlib import Path

import typer

from investbot import cli as _cli
from investbot.cli import app
from investbot import rebalance
from investbot.audit import DEFAULT_AUDIT_PATH, AuditLog
from investbot.market import MARKET_HOURS_PATH, StaleQuoteError, tradable_quote
from investbot.orderfile import load_orders
from investbot.orders import limit_price_for
from investbot.risk import ProposedOrder
from investbot.state import state_from_account
from investbot.transport import get_json
from investbot.auth import session_of
```

```bash
sed -i -E 's/\b(_client|_settings|_load_policy|load_settings|load_client|execute_orders|load_limits)\(/_cli.\1(/g' src/investbot/cli/trade.py
```

`_execution_inputs`, `_price_for`, `_sized` are called by bare name within the module — leave those.

Add `from . import trade  # noqa: E402,F401`.

- [ ] **Step 4: Run the suite and the boundary tests specifically**

Run: `uv run pytest tests/test_boundaries.py -v && uv run pytest -q`
Expected: `test_only_place_may_arm_execution`, `test_place_is_the_command_that_carries_live` and `test_place_is_not_exposed_over_mcp` still pass — check `_command_source` in `tests/test_boundaries.py` reads `SRC / "cli.py"`; **change it to `SRC / "cli" / "trade.py"`** and re-run. Full count unchanged.

- [ ] **Step 5: Commit**

```bash
git add src/investbot/cli/ tests/
git commit -m "refactor(cli): extract place, execute, orders into cli/trade.py

The boundary test that asserts only place carries --live now reads
cli/trade.py. Trading commands are in one file a reviewer can hold."
```

### Task 1.8: Extract `cli/plan.py` and finish

**Files:**
- Create: `src/investbot/cli/plan.py`
- Modify: `src/investbot/cli/__init__.py`, `tests/test_cli_layout.py`

- [ ] **Step 1: Add the layout row** `("plan", {"goals", "plan"}),` and see it fail.

- [ ] **Step 2: Create the module**

Cut `_print_goals`, `goals`, `plan` into `src/investbot/cli/plan.py`:

```python
"""Sequencing harvest, rebalance and deployment into one plan a person
then translates into orders.toml. See docs/JUDGMENT.md."""
import datetime as _dt
from decimal import Decimal

import typer

from investbot import cli as _cli
from investbot.cli import app
from investbot import rebalance
from investbot.ledger import DEFAULT_LEDGER_PATH, Ledger
from investbot.plan import HarvestIntent, build_plan
from investbot.state import state_from_account
from investbot.tlh import harvest_candidates, size_harvest, loss_target_for
from investbot.imports import realized_summary
```

```bash
sed -i -E 's/\b(_client|_load_policy|_account_last_four|live_quantities|_live_prices|resolve_prices|load_settings)\(/_cli.\1(/g' src/investbot/cli/plan.py
```

Add `from . import plan  # noqa: E402,F401`.

- [ ] **Step 3: Add the completeness assertion to the layout test**

Append to `tests/test_cli_layout.py`:

```python
def test_the_package_init_registers_no_commands_itself():
    """__init__ holds app and shared helpers. A command left there is a
    command that escaped the split."""
    from investbot import cli

    stragglers = {
        c.callback.__name__ for c in cli.app.registered_commands
        if c.callback.__module__ == "investbot.cli"
    }
    assert stragglers == set()


def test_every_command_is_in_exactly_one_module():
    from investbot import cli

    names = [c.callback.__name__ for c in cli.app.registered_commands]
    assert len(names) == len(set(names))
    assert len(names) == 28, names  # the count at the time of the split
```

- [ ] **Step 4: Run the suite and check `__init__.py` size**

Run: `uv run pytest -q && wc -l src/investbot/cli/*.py`
Expected: count unchanged; `__init__.py` under 250 lines — app, `_settings`, `_client`, `_load_policy`, `_account_last_four`, `live_quantities`, `_live_prices`, `resolve_prices`, imports, and the seven `from . import` lines. Nothing else.

- [ ] **Step 5: Update the README layout block**

In `README.md`, the `## Layout` block's last line `cli.py         everything a person types` becomes:

```
  cli/           everything a person types, one module per subsystem
```

- [ ] **Step 6: Commit**

```bash
git add -A
git commit -m "refactor(cli): extract goals and plan; cli/__init__.py is now the hub

Phase 1 complete. __init__.py holds app, shared helpers, and the
third-party names tests patch; each subsystem's commands live in one
file. A layout test pins every command to its module and asserts none
stayed behind."
```

---

## Phase 2 — The broker seam

**Read the spec first.** Every name below is defined there.

**File structure after Phase 2:**

```
src/investbot/brokers/
  __init__.py      REGISTRY, load_broker(settings) -> Broker
  protocol.py      Broker Protocol; TradableQuote, MarketHours, OrderRecord,
                   Trade, PlaceableOrder, Placement; ORDER_STATUSES
  http.py          classify(status) -> "placed" | "rejected" | "ambiguous"
  fake.py          FakeBroker
  schwab/
    __init__.py    SchwabBroker
    auth.py        (moved) the only schwab-py import
    transport.py   (moved) get_json with retry; GETs only
    parse.py       every Schwab wire-format parser
    orders.py      to_spec, preview, place; post_once lives here now
    exports.py     (moved from imports.py) the CSV importers
src/investbot/
  market.py        neutral: validate_quote, assert_market_open(MarketHours)
  reconcile.py     consumes OrderRecord
  orders.py        build() -> PlaceableOrder with no spec
  execute.py       execute_orders(proposals, *, broker, account, account_ref, ...)
  sync.py          rows_from_trades(trades, account); trades_from_transactions gone
  client.py        DELETED
  auth.py, transport.py, imports.py   DELETED (moved)
tests/brokers/
  conformance.py   the contract every connector must pass
  test_fake.py
  test_schwab_parse.py, test_schwab_orders.py
```

### Task 2.1: Neutral models and the `Broker` Protocol

**Files:**
- Create: `src/investbot/brokers/__init__.py` (empty for now), `src/investbot/brokers/protocol.py`
- Test: `tests/brokers/__init__.py` (empty), `tests/brokers/test_protocol.py`

**Interfaces:**
- Produces, exactly:

```python
ORDER_STATUSES = frozenset({"WORKING", "FILLED", "CANCELED", "REJECTED", "EXPIRED", "REPLACED"})

@dataclass(frozen=True)
class TradableQuote:   symbol: str; bid: Decimal; ask: Decimal; quote_time: dt.datetime
                       # properties mid, spread_bp — moved verbatim from market.py
@dataclass(frozen=True)
class MarketHours:     open: dt.datetime; close: dt.datetime
@dataclass(frozen=True)
class OrderRecord:     order_id: int | None; symbol: str; side: str; quantity: Decimal;
                       status: str; entered: dt.date | None
@dataclass(frozen=True)
class Trade:           external_id: str | None; symbol: str; description: str; side: str;
                       quantity: Decimal; price: Decimal | None; fees: Decimal | None;
                       amount: Decimal | None; trade_date: dt.date
@dataclass(frozen=True)
class PlaceableOrder:  symbol: str; side: str; shares: int; limit_price: Decimal
                       # property notional = shares * limit_price
@dataclass(frozen=True)
class Placement:       order_id: int | None

class Broker(Protocol):  # the nine methods from the spec, signatures verbatim
```

- [ ] **Step 1: Write the failing tests**

`tests/brokers/test_protocol.py`:

```python
"""The neutral models every connector speaks in."""
import datetime as dt
from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from investbot.brokers.protocol import (
    ORDER_STATUSES, MarketHours, OrderRecord, PlaceableOrder, Placement,
    Trade, TradableQuote,
)

NOW = dt.datetime(2026, 9, 2, 15, 0, tzinfo=dt.timezone.utc)


def test_tradable_quote_mid_and_spread():
    q = TradableQuote("VTI", Decimal("100.00"), Decimal("100.10"), NOW)
    assert q.mid == Decimal("100.05")
    assert q.spread_bp.quantize(Decimal("0.01")) == Decimal("9.995").quantize(Decimal("0.01"))


def test_models_are_frozen():
    q = TradableQuote("VTI", Decimal("1"), Decimal("2"), NOW)
    with pytest.raises(FrozenInstanceError):
        q.bid = Decimal("3")


def test_placeable_notional_is_decimal():
    o = PlaceableOrder("VTI", "BUY", 3, Decimal("106.83"))
    assert o.notional == Decimal("320.49")
    assert isinstance(o.notional, Decimal)


def test_order_record_status_vocabulary_is_closed():
    assert "FILLED" in ORDER_STATUSES
    assert "PENDING_ACTIVATION" not in ORDER_STATUSES  # Schwab's; a connector maps it


def test_placement_may_carry_no_id():
    """Schwab returns the id only in a header; a broker that returns none
    is still a placement, and the caller reconciles later."""
    assert Placement(order_id=None).order_id is None
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/brokers/test_protocol.py -v`
Expected: FAIL — `ModuleNotFoundError: investbot.brokers`.

- [ ] **Step 3: Create the package and models**

`src/investbot/brokers/__init__.py`:

```python
"""Brokerage connectors. One `Broker` per installation, chosen by config.

See docs/superpowers/specs/2026-09-02-broker-seam-design.md.
"""
```

`src/investbot/brokers/protocol.py`:

```python
"""The interface every brokerage connector implements, and the neutral
models it speaks in. Nothing in this module knows any broker's wire format.

The contract on `place_order` is the part a contributor can get wrong in a
way that costs money. It is stated on the method, enforced by
tests/brokers/conformance.py, and re-enforced by a boundary test that
forbids a loop in any connector's place_order.
"""
import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol, Sequence

from ..auth import TokenStatus  # moved in Task 2.3; the import path changes then
from ..models import Account, AccountRef

#: Neutral order statuses. A connector maps its broker's onto these.
ORDER_STATUSES = frozenset(
    {"WORKING", "FILLED", "CANCELED", "REJECTED", "EXPIRED", "REPLACED"}
)


@dataclass(frozen=True)
class TradableQuote:
    symbol: str
    bid: Decimal
    ask: Decimal
    quote_time: dt.datetime

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / Decimal("2")

    @property
    def spread_bp(self) -> Decimal:
        return (self.ask - self.bid) / self.mid * Decimal("10000")


@dataclass(frozen=True)
class MarketHours:
    """The regular session for one day. None from the broker means "not a
    trading day" or "unknown"; both refuse to trade."""
    open: dt.datetime
    close: dt.datetime


@dataclass(frozen=True)
class OrderRecord:
    order_id: int | None
    symbol: str
    side: str
    quantity: Decimal
    status: str
    #: None when the broker did not date it; treated as "might be today".
    entered: dt.date | None


@dataclass(frozen=True)
class Trade:
    """One fill, as the broker reports it. `side` is "Buy" or "Sell"."""
    external_id: str | None
    symbol: str
    description: str
    side: str
    quantity: Decimal
    price: Decimal | None
    fees: Decimal | None
    amount: Decimal | None
    trade_date: dt.date


@dataclass(frozen=True)
class PlaceableOrder:
    """A limit order ready to send. No wire format here; the connector
    builds its own from these four fields."""
    symbol: str
    side: str
    shares: int
    limit_price: Decimal

    @property
    def notional(self) -> Decimal:
        return Decimal(self.shares) * self.limit_price


@dataclass(frozen=True)
class Placement:
    order_id: int | None


class Broker(Protocol):
    """One brokerage connection.

    Every method is read-only except `preview_order` and `place_order`,
    which are the ONLY way an order reaches a broker.

    Contract on `place_order`:
      1. Attempt exactly once. No loop, no retry, no "try again on timeout".
      2. Return `Placement` only on an unambiguous success.
      3. Raise `OrderRejectedError` only when the broker unambiguously
         refused and nothing was placed.
      4. Raise `AmbiguousOutcomeError` for anything else -- a timeout, a
         5xx, a dropped connection, an unrecognised response. The order
         may exist. The caller aborts the run and reconciles by hand.
    `preview_order` follows the same rules and may never place.
    """

    def token_status(self) -> TokenStatus: ...
    def accounts(self) -> list[Account]: ...
    def account_refs(self) -> list[AccountRef]: ...
    def quotes(self, symbols: Sequence[str]) -> dict[str, TradableQuote]: ...
    def market_hours(self, day: dt.date) -> MarketHours | None: ...
    def orders(self, account: AccountRef, *, since: dt.date) -> list[OrderRecord]: ...
    def transactions(self, account: AccountRef, *, since: dt.date) -> list[Trade]: ...
    def preview_order(self, account: AccountRef, order: PlaceableOrder) -> None: ...
    def place_order(self, account: AccountRef, order: PlaceableOrder) -> Placement: ...
```

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/brokers/test_protocol.py -v && uv run pytest -q`
Expected: 5 PASS; full suite unchanged.

- [ ] **Step 5: Commit**

```bash
git add src/investbot/brokers tests/brokers
git commit -m "feat(brokers): the Broker protocol and the neutral models it speaks in

Nothing calls it yet. The models carry no wire format; the contract on
place_order is on the method because it is the part a contributor can
get wrong in a way that costs money."
```

### Task 2.2: `brokers/http.py` — the shared outcome classifier

**Files:**
- Create: `src/investbot/brokers/http.py`
- Test: `tests/brokers/test_http.py`

**Interfaces:**
- Produces: `classify(status: int) -> Literal["placed", "rejected", "ambiguous"]`; `AMBIGUOUS_CLIENT_STATUSES = frozenset({408, 425})`.

- [ ] **Step 1: Write the failing tests**

```python
"""Which HTTP outcomes mean placed, refused, or unknown.

Lifted from execute.post_once so an HTTP-based connector does not re-derive
which codes are ambiguous. 408 and 425 are the dangerous ones: the request
may have been processed."""
import pytest

from investbot.brokers.http import classify


@pytest.mark.parametrize("status", [200, 201])
def test_success_codes_are_placed(status):
    assert classify(status) == "placed"


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_clean_client_errors_are_rejected(status):
    assert classify(status) == "rejected"


@pytest.mark.parametrize("status", [408, 425, 500, 502, 503, 504])
def test_timeouts_and_server_errors_are_ambiguous(status):
    assert classify(status) == "ambiguous"


@pytest.mark.parametrize("status", [100, 302, 600])
def test_anything_unrecognised_is_ambiguous(status):
    """Fail closed: a code we did not anticipate might mean placed."""
    assert classify(status) == "ambiguous"
```

- [ ] **Step 2: Run to verify failure** — `ModuleNotFoundError`.

- [ ] **Step 3: Implement**

```python
"""HTTP outcome classification for connectors that POST orders."""
from typing import Literal

#: Timeouts are the dangerous case: the order may already exist.
AMBIGUOUS_CLIENT_STATUSES = frozenset({408, 425})

Outcome = Literal["placed", "rejected", "ambiguous"]


def classify(status: int) -> Outcome:
    """placed on 2xx success; rejected on a clean 4xx; ambiguous otherwise.

    Ambiguous is the fail-closed default. A code this function has not seen
    is treated as "the order may exist", never as "nothing happened"."""
    if status in (200, 201):
        return "placed"
    if status in AMBIGUOUS_CLIENT_STATUSES or status >= 500:
        return "ambiguous"
    if 400 <= status < 500:
        return "rejected"
    return "ambiguous"
```

- [ ] **Step 4: Run** — 15 PASS; full suite unchanged.

- [ ] **Step 5: Commit** `git add -A && git commit -m "feat(brokers): shared HTTP outcome classifier"`

### Task 2.3: Move `auth.py` and `transport.py` under `brokers/schwab/`

**Files:**
- Move: `src/investbot/auth.py` → `src/investbot/brokers/schwab/auth.py`
- Move: `src/investbot/transport.py` → `src/investbot/brokers/schwab/transport.py`
- Create: `src/investbot/brokers/schwab/__init__.py` (empty for now)
- Modify: every importer of `.auth` / `.transport`: `client.py`, `cli/__init__.py`, `cli/trade.py`, `mcp_server.py`, `execute.py`, `brokers/protocol.py`, tests.
- Modify: `tests/test_boundaries.py::test_schwab_py_is_only_imported_in_auth`

- [ ] **Step 1: Update the boundary test first, so it fails**

In `tests/test_boundaries.py`:

```python
def test_schwab_py_is_only_imported_in_the_schwab_connector():
    """schwab-py stays behind one file so the dependency can be replaced --
    and so a second connector cannot reach for it by accident."""
    allowed = SRC / "brokers" / "schwab" / "auth.py"
    offenders = []
    for path in SRC.rglob("*.py"):
        if path == allowed:
            continue
        if re.search(r"^\s*(from|import)\s+schwab\b", path.read_text(), re.MULTILINE):
            offenders.append(str(path.relative_to(SRC)))
    assert offenders == [], f"schwab-py imported outside brokers/schwab/auth.py: {offenders}"
```

Run: `uv run pytest tests/test_boundaries.py -k schwab_py -v`
Expected: FAIL — `auth.py` still at the old path imports schwab.

- [ ] **Step 2: Move both files**

```bash
mkdir -p src/investbot/brokers/schwab && touch src/investbot/brokers/schwab/__init__.py
git mv src/investbot/auth.py src/investbot/brokers/schwab/auth.py
git mv src/investbot/transport.py src/investbot/brokers/schwab/transport.py
```

- [ ] **Step 3: Fix the moved files' own relative imports**

In `brokers/schwab/auth.py`: `from .config import` → `from ...config import`; `from .errors import` → `from ...errors import`. In `brokers/schwab/transport.py`: `from .errors import` → `from ...errors import`.

- [ ] **Step 4: Repoint every importer**

```bash
grep -rlE 'from \.(auth|transport) import|from investbot\.(auth|transport) import|from \.\.(auth|transport) import' src tests
```

For each hit, change the module path to `investbot.brokers.schwab.auth` / `investbot.brokers.schwab.transport` (absolute imports are fine in tests; use the shortest correct relative form in `src`). `brokers/protocol.py` becomes `from .schwab.auth import TokenStatus` — **temporarily**; Task 2.8 moves `TokenStatus` to `protocol.py` so the Protocol does not import a connector.

- [ ] **Step 5: Run everything**

Run: `uv run pytest -q`
Expected: full count + 0 new; the schwab_py boundary test now passes. Also `uv run investbot token` prints the token line — the console script still resolves `load_client`.

- [ ] **Step 6: Commit**

```bash
git add -A
git commit -m "refactor(brokers): move auth.py and transport.py under brokers/schwab/

Pure moves plus import path updates. The schwab-py boundary test now
names the new path."
```

### Task 2.4: `brokers/schwab/parse.py` — every wire-format parser in one place

**Files:**
- Create: `src/investbot/brokers/schwab/parse.py`
- Modify: `src/investbot/models.py` — remove `parse_accounts`, `parse_account_numbers`, `parse_quotes` (keep the models)
- Test: `tests/brokers/test_schwab_parse.py`

**Interfaces:**
- Produces:

```python
parse_accounts(payload) -> list[Account]              # moved from models.py
parse_account_numbers(payload) -> list[AccountRef]    # moved
parse_quotes(payload) -> list[Quote]                  # moved (the inspection Quote)
parse_tradable_quote(symbol: str, entry: dict) -> TradableQuote   # raises StaleQuoteError on malformed
parse_hours(payload, day: dt.date) -> MarketHours | None
parse_orders(payload: list[dict]) -> list[OrderRecord]
parse_transactions(payload: list[dict]) -> list[Trade]
```

- [ ] **Step 1: Write the failing tests**

`tests/brokers/test_schwab_parse.py`:

```python
"""Schwab's wire format, parsed into the neutral models. Every Schwab-ism
the rest of the system used to know about is asserted here and nowhere else."""
import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import pytest

from investbot.brokers.protocol import MarketHours, OrderRecord, Trade, TradableQuote
from investbot.brokers.schwab.parse import (
    parse_hours, parse_orders, parse_tradable_quote, parse_transactions,
)
from investbot.errors import StaleQuoteError

FIX = Path(__file__).parent.parent / "fixtures"
UTC = dt.timezone.utc


def test_quote_time_is_epoch_milliseconds():
    """Treating it as seconds makes every quote read as decades stale."""
    entry = {"quote": {"quoteTime": 1788367571406, "bidPrice": "82.81", "askPrice": "82.9"}}
    q = parse_tradable_quote("VSGX", entry)
    assert q.quote_time == dt.datetime.fromtimestamp(1788367571.406, tz=UTC)
    assert q.bid == Decimal("82.81") and isinstance(q.bid, Decimal)


def test_quote_without_timestamp_is_refused():
    with pytest.raises(StaleQuoteError):
        parse_tradable_quote("VSGX", {"quote": {"bidPrice": "1", "askPrice": "2"}})


def test_crossed_market_is_refused():
    with pytest.raises(StaleQuoteError, match="crossed"):
        parse_tradable_quote("X", {"quote": {"quoteTime": 1, "bidPrice": "2", "askPrice": "1"}})


def test_hours_come_from_the_regular_session_window():
    payload = {"equity": {"EQ": {"isOpen": True, "sessionHours": {"regularMarket": [
        {"start": "2026-09-02T09:30:00-04:00", "end": "2026-09-02T16:00:00-04:00"}]}}}}
    hours = parse_hours(payload, dt.date(2026, 9, 2))
    assert hours == MarketHours(
        dt.datetime.fromisoformat("2026-09-02T09:30:00-04:00"),
        dt.datetime.fromisoformat("2026-09-02T16:00:00-04:00"))


def test_a_non_trading_day_is_none():
    """isOpen means 'today is a trading day', not 'open right now'."""
    assert parse_hours({"equity": {"EQ": {"isOpen": False}}}, dt.date(2026, 9, 5)) is None


def test_malformed_hours_are_none():
    assert parse_hours({}, dt.date(2026, 9, 2)) is None


def test_orders_map_status_and_legs():
    payload = [{"orderId": 42, "status": "FILLED", "enteredTime": "2026-09-02T17:04:24+0000",
                "orderLegCollection": [{"instruction": "BUY", "quantity": 3,
                                        "instrument": {"symbol": "TIP"}}]}]
    (rec,) = parse_orders(payload)
    assert rec == OrderRecord(42, "TIP", "BUY", Decimal("3"), "FILLED", dt.date(2026, 9, 2))


@pytest.mark.parametrize("schwab,neutral", [
    ("PENDING_ACTIVATION", "WORKING"), ("QUEUED", "WORKING"), ("WORKING", "WORKING"),
    ("ACCEPTED", "WORKING"), ("FILLED", "FILLED"), ("CANCELED", "CANCELED"),
    ("REJECTED", "REJECTED"), ("EXPIRED", "EXPIRED"), ("REPLACED", "REPLACED"),
])
def test_order_statuses_map_onto_the_neutral_set(schwab, neutral):
    payload = [{"orderId": 1, "status": schwab, "orderLegCollection": [
        {"instruction": "BUY", "quantity": 1, "instrument": {"symbol": "X"}}]}]
    assert parse_orders(payload)[0].status == neutral


def test_an_undated_order_has_no_entered_date():
    payload = [{"orderId": 1, "status": "WORKING", "orderLegCollection": [
        {"instruction": "BUY", "quantity": 1, "instrument": {"symbol": "X"}}]}]
    assert parse_orders(payload)[0].entered is None


def test_transactions_take_direction_from_the_sign_of_the_security_leg():
    """Schwab reports a sale as a negative amount and names no side."""
    txns = json.loads((FIX / "transactions.json").read_text())
    trades = parse_transactions(txns)
    assert trades and all(t.side in ("Buy", "Sell") for t in trades)
    assert all(isinstance(t.quantity, Decimal) and t.quantity > 0 for t in trades)


def test_transaction_fees_are_summed_across_currency_legs():
    payload = [{"activityId": 1, "type": "TRADE", "status": "VALID",
                "tradeDate": "2026-08-24T14:12:31+0000", "netAmount": "89997.90",
                "transferItems": [
                    {"instrument": {"assetType": "CURRENCY", "symbol": "CURRENCY_USD"},
                     "amount": "2.0", "feeType": "SEC_FEE"},
                    {"instrument": {"assetType": "CURRENCY", "symbol": "CURRENCY_USD"},
                     "amount": "0.1", "feeType": "TAF_FEE"},
                    {"instrument": {"assetType": "COLLECTIVE_INVESTMENT", "symbol": "XLK"},
                     "amount": "-500.0", "price": "180.00"}]}]
    (t,) = parse_transactions(payload)
    assert t == Trade("1", "XLK", "", "Sell", Decimal("500.0"), Decimal("180.00"),
                      Decimal("2.1"), Decimal("89997.90"), dt.date(2026, 8, 24))


def test_non_valid_transactions_are_skipped():
    payload = [{"activityId": 1, "type": "TRADE", "status": "PENDING", "transferItems": []}]
    assert parse_transactions(payload) == []
```

- [ ] **Step 2: Run to verify failure** — `ModuleNotFoundError: investbot.brokers.schwab.parse`.

- [ ] **Step 3: Create the module**

`src/investbot/brokers/schwab/parse.py`. Move `parse_accounts`, `parse_account_numbers`, `parse_quotes` verbatim from `models.py` (with their `ParseError` handling), then add:

```python
"""Schwab wire format -> neutral models. Every Schwab-ism lives here.

Verified against live captures, not documentation:
  * quoteTime is epoch MILLISECONDS.
  * markets.isOpen means "today is a trading day", not "open right now";
    the regularMarket window is the real answer.
  * a sale is a negative amount on the security leg; no side is named.
  * fees arrive as separate CURRENCY legs and must be summed.
"""
import datetime as dt
from decimal import Decimal

from ...errors import ParseError, StaleQuoteError
from ...models import Account, AccountRef, Quote
from ..protocol import MarketHours, OrderRecord, Trade, TradableQuote

UTC = dt.timezone.utc
ZERO = Decimal("0")
_CURRENCY = "CURRENCY"

#: Schwab order statuses -> the neutral vocabulary in protocol.ORDER_STATUSES.
_STATUS = {
    "AWAITING_PARENT_ORDER": "WORKING", "AWAITING_CONDITION": "WORKING",
    "AWAITING_STOP_CONDITION": "WORKING", "AWAITING_MANUAL_REVIEW": "WORKING",
    "ACCEPTED": "WORKING", "AWAITING_UR_OUT": "WORKING",
    "PENDING_ACTIVATION": "WORKING", "QUEUED": "WORKING", "WORKING": "WORKING",
    "NEW": "WORKING", "AWAITING_RELEASE_TIME": "WORKING",
    "PENDING_ACKNOWLEDGEMENT": "WORKING", "PENDING_RECALL": "WORKING",
    "FILLED": "FILLED", "CANCELED": "CANCELED", "PENDING_CANCEL": "CANCELED",
    "REJECTED": "REJECTED", "EXPIRED": "EXPIRED", "REPLACED": "REPLACED",
    "PENDING_REPLACE": "REPLACED", "UNKNOWN": "WORKING",
}


def parse_tradable_quote(symbol: str, entry: dict) -> TradableQuote:
    """Bid, ask and timestamp from one entry of the quotes payload. Refuses
    anything a marketable limit could not be priced from."""
    quote = (entry or {}).get("quote") or {}
    raw_time = quote.get("quoteTime")
    if raw_time is None:
        raise StaleQuoteError(f"{symbol}: quote carries no timestamp.")
    quote_time = dt.datetime.fromtimestamp(int(raw_time) / 1000, tz=UTC)
    bid, ask = quote.get("bidPrice"), quote.get("askPrice")
    if bid is None or ask is None:
        raise StaleQuoteError(f"{symbol}: quote is missing a bid or ask.")
    bid, ask = Decimal(str(bid)), Decimal(str(ask))
    if bid <= 0 or ask <= 0:
        raise StaleQuoteError(f"{symbol}: non-positive bid or ask ({bid}/{ask}).")
    if bid > ask:
        raise StaleQuoteError(f"{symbol}: crossed market, bid {bid} above ask {ask}.")
    return TradableQuote(symbol=symbol, bid=bid, ask=ask, quote_time=quote_time)


def parse_hours(payload, day: dt.date) -> MarketHours | None:
    """The regular equity session, or None for a non-trading day or a
    payload that does not carry one. Both refuse to trade upstream."""
    try:
        eq = payload["equity"]["EQ"]
        if not bool(eq["isOpen"]):
            return None
        window = eq["sessionHours"]["regularMarket"][0]
        return MarketHours(
            open=dt.datetime.fromisoformat(window["start"]),
            close=dt.datetime.fromisoformat(window["end"]),
        )
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def _entered(entry: dict) -> dt.date | None:
    raw = entry.get("enteredTime")
    if not raw:
        return None
    try:
        return dt.datetime.strptime(str(raw)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def parse_orders(payload) -> list[OrderRecord]:
    records: list[OrderRecord] = []
    for entry in payload or []:
        if not isinstance(entry, dict):
            continue
        status = _STATUS.get(str(entry.get("status", "")).upper(), "WORKING")
        order_id = entry.get("orderId")
        entered = _entered(entry)
        for leg in entry.get("orderLegCollection") or []:
            try:
                records.append(OrderRecord(
                    order_id=int(order_id) if order_id is not None else None,
                    symbol=leg["instrument"]["symbol"],
                    side=leg["instruction"],
                    quantity=Decimal(str(leg.get("quantity", "0"))),
                    status=status,
                    entered=entered,
                ))
            except (KeyError, TypeError):
                continue
    return records


def _trade_date(raw: str) -> dt.date:
    try:
        return dt.datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
    except ValueError as exc:
        raise ParseError(f"unparseable transaction time {raw!r}") from exc


def parse_transactions(payload) -> list[Trade]:
    trades: list[Trade] = []
    for txn in payload or []:
        if txn.get("type") != "TRADE" or txn.get("status") != "VALID":
            continue
        items = txn.get("transferItems") or []
        fees = sum((Decimal(str(i.get("amount", "0"))) for i in items if i.get("feeType")), ZERO)
        for item in items:
            instrument = item.get("instrument") or {}
            if instrument.get("assetType") == _CURRENCY or item.get("feeType"):
                continue
            symbol = instrument.get("symbol")
            amount = Decimal(str(item.get("amount", "0")))
            if not symbol or amount == ZERO:
                continue
            price = item.get("price")
            trades.append(Trade(
                external_id=str(txn["activityId"]) if txn.get("activityId") is not None else None,
                symbol=symbol,
                description=instrument.get("description") or "",
                side="Buy" if amount > ZERO else "Sell",
                quantity=abs(amount),
                price=Decimal(str(price)) if price is not None else None,
                fees=fees or None,
                amount=Decimal(str(txn["netAmount"])) if txn.get("netAmount") is not None else None,
                trade_date=_trade_date(txn.get("tradeDate") or txn.get("time")),
            ))
    return trades
```

Then in `models.py` delete the three `parse_*` functions and repoint their importers (`client.py`, tests) to `investbot.brokers.schwab.parse`.

- [ ] **Step 4: Run** — new tests PASS; full suite unchanged (existing `test_models.py` parse tests now import from the new path).

- [ ] **Step 5: Commit** `git add -A && git commit -m "feat(brokers/schwab): every wire-format parser in parse.py"`

### Task 2.5: `market.py` becomes neutral

**Files:**
- Modify: `src/investbot/market.py` — delete `TradableQuote` (now in protocol), `regular_session`, `tradable_quote`, `MARKET_HOURS_PATH`; add `validate_quote`, rewrite `assert_market_open`.
- Modify: `src/investbot/execute.py` (call sites), `src/investbot/cli/trade.py::_price_for`
- Modify: `tests/test_market.py`

**Interfaces:**
- Produces:

```python
validate_quote(quote: TradableQuote, *, now: dt.datetime | None = None,
               max_age: dt.timedelta = MAX_QUOTE_AGE) -> TradableQuote   # raises StaleQuoteError
assert_market_open(hours: MarketHours | None, now: dt.datetime | None = None) -> None
```

- [ ] **Step 1: Rewrite the market tests to the neutral surface**

In `tests/test_market.py`, every `tradable_quote("VTI", quote_entry(age_seconds=N), now=NOW)` becomes `validate_quote(TradableQuote("VTI", Decimal("100"), Decimal("100.10"), NOW - dt.timedelta(seconds=N)), now=NOW)`. Every `assert_market_open(payload, now=...)` becomes `assert_market_open(MarketHours(open, close), now=...)`, with the non-trading-day case passing `None`. The malformed-payload cases move to `tests/brokers/test_schwab_parse.py` (Task 2.4 already covers them). Keep the docstrings — they carry the reasons.

Run: `uv run pytest tests/test_market.py -q`
Expected: FAIL — `validate_quote` undefined.

- [ ] **Step 2: Rewrite `market.py`**

```python
"""Market-hours and quote-freshness gates. Neutral: they take the models a
connector produces and know nothing about any wire format.

Both fail closed. A missing hours window or an over-age quote means "do not
trade", never "assume it is fine".
"""
import datetime as dt

from .brokers.protocol import MarketHours, TradableQuote
from .errors import MarketClosedError, StaleQuoteError

UTC = dt.timezone.utc

#: (unchanged 600s comment block from today's market.py goes here)
MAX_QUOTE_AGE = dt.timedelta(seconds=600)


def validate_quote(
    quote: TradableQuote,
    *,
    now: dt.datetime | None = None,
    max_age: dt.timedelta = MAX_QUOTE_AGE,
) -> TradableQuote:
    """Refuse a quote too old to price a marketable limit from."""
    now = now or dt.datetime.now(UTC)
    age = now - quote.quote_time
    if age > max_age:
        raise StaleQuoteError(f"{quote.symbol}: quote is {age.total_seconds():.0f}s old.")
    return quote


def assert_market_open(hours: MarketHours | None, now: dt.datetime | None = None) -> None:
    """Raise MarketClosedError unless the regular session is open right now.

    None means the broker reported no session -- a non-trading day, or a
    response it could not read. Both refuse."""
    now = now or dt.datetime.now(UTC)
    if hours is None:
        raise MarketClosedError("No regular session today; refusing to trade.")
    if not (hours.open <= now <= hours.close):
        raise MarketClosedError(
            f"Outside the regular session ({hours.open.isoformat()} to {hours.close.isoformat()})."
        )
```

- [ ] **Step 3: Repoint `execute.py` and `cli/trade.py`** to import `TradableQuote` from `brokers.protocol` and call `validate_quote` — they still fail until Task 2.10 rewires them fully; for now make them import-clean (`uv run python -c "import investbot.execute, investbot.cli"` exits 0).

- [ ] **Step 4: Run** — `uv run pytest -q`. Expected: the market tests pass; `test_execute_pipeline.py` and `test_cli_place.py` may fail on the old `tradable_quote` name — **that is expected until Task 2.10**; note the failing count and carry on. Do not commit red: squash Tasks 2.5–2.10 into a branch-free sequence by finishing them before the next commit if the suite is red. If it is green, commit here.

- [ ] **Step 5: Commit (if green)** `git commit -am "refactor(market): neutral validate_quote and assert_market_open over MarketHours"`

### Task 2.6: `reconcile.py` consumes `OrderRecord`

**Files:**
- Modify: `src/investbot/reconcile.py`, `tests/test_reconcile.py`

- [ ] **Step 1: Rewrite the tests to build `OrderRecord`s**

```python
from investbot.brokers.protocol import OrderRecord
from investbot.reconcile import is_duplicate, placed_today

TODAY = dt.date(2026, 9, 2)

def rec(symbol="TIP", side="BUY", status="FILLED", entered=TODAY):
    return OrderRecord(1, symbol, side, Decimal("1"), status, entered)

def test_a_live_order_entered_today_is_a_duplicate():
    assert is_duplicate("TIP", "BUY", [rec()], TODAY)

def test_a_dead_order_is_not():
    assert not is_duplicate("TIP", "BUY", [rec(status="CANCELED")], TODAY)

def test_yesterdays_order_is_not():
    assert not is_duplicate("TIP", "BUY", [rec(entered=TODAY - dt.timedelta(days=1))], TODAY)

def test_an_undated_order_fails_closed_as_today():
    assert is_duplicate("TIP", "BUY", [rec(entered=None)], TODAY)
```

- [ ] **Step 2: Rewrite `reconcile.py`**

```python
"""Duplicate detection against the broker's own order record.

There is no idempotency key, so the broker's order list is the
authoritative answer to "did we already place this?" -- and it survives our
process dying, which is why no local write-ahead journal is needed for
correctness. (Phase 3 adds a ledger table for the multi-day case.)
"""
import datetime as dt

from .brokers.protocol import OrderRecord

DEAD_STATUSES = frozenset({"CANCELED", "REJECTED", "EXPIRED", "REPLACED"})


def placed_today(orders: list[OrderRecord], today: dt.date) -> set[tuple[str, str]]:
    """Every (symbol, side) with a live order entered today. An undated
    order fails closed: it might be from today."""
    return {
        (o.symbol, o.side) for o in orders
        if o.status not in DEAD_STATUSES and (o.entered is None or o.entered == today)
    }


def is_duplicate(symbol: str, side: str, orders: list[OrderRecord], today: dt.date) -> bool:
    return (symbol, side) in placed_today(orders, today)
```

- [ ] **Step 3: Run and commit** — `uv run pytest tests/test_reconcile.py -q` PASS. Commit: `git commit -am "refactor(reconcile): consume OrderRecord, not Schwab dicts"`.

### Task 2.7: `orders.py` loses the spec; `brokers/schwab/orders.py` gains it plus `post_once`

**Files:**
- Modify: `src/investbot/orders.py` — `PlaceableOrder` is now imported from `brokers.protocol`; `build()` returns it without `spec`.
- Create: `src/investbot/brokers/schwab/orders.py`
- Modify: `src/investbot/execute.py` — delete `post_once`, `extract_order_id`, `_ORDER_LOCATION`, `PREVIEW_PATH`, `ORDERS_PATH` (they move).
- Test: `tests/brokers/test_schwab_orders.py`; modify `tests/test_orders.py`, `tests/test_post_once.py` (moves to `tests/brokers/`).

**Interfaces:**
- Produces in `brokers/schwab/orders.py`:

```python
PREVIEW_PATH = "/trader/v1/accounts/{}/previewOrder"
ORDERS_PATH = "/trader/v1/accounts/{}/orders"
to_spec(order: PlaceableOrder) -> dict                       # the Schwab JSON
post_once(session, path, payload, *, timeout=30.0)           # moved verbatim; uses http.classify
extract_order_id(response) -> int | None                     # moved verbatim
preview(session, account_hash: str, order: PlaceableOrder) -> None
place(session, account_hash: str, order: PlaceableOrder) -> Placement
```

- [ ] **Step 1: Tests for the connector's order module**

`tests/brokers/test_schwab_orders.py`:

```python
"""The Schwab order path: spec shape, one POST, outcome classification."""
from decimal import Decimal

import pytest

from investbot.brokers.protocol import PlaceableOrder, Placement
from investbot.brokers.schwab.orders import (
    ORDERS_PATH, PREVIEW_PATH, extract_order_id, place, post_once, preview, to_spec,
)
from investbot.errors import AmbiguousOutcomeError, OrderRejectedError

ORDER = PlaceableOrder("VSGX", "BUY", 108, Decimal("82.85"))


class Response:
    def __init__(self, status, headers=None):
        self.status_code, self.headers = status, headers or {}


class Session:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def post(self, url, json=None, timeout=None):
        self.calls.append((url, json))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_spec_is_a_day_limit_order_with_a_string_price():
    spec = to_spec(ORDER)
    assert spec["orderType"] == "LIMIT" and spec["duration"] == "DAY"
    assert spec["price"] == "82.85"                       # never a float
    leg = spec["orderLegCollection"][0]
    assert leg == {"instruction": "BUY", "quantity": 108,
                   "instrument": {"assetType": "EQUITY", "symbol": "VSGX"}}


def test_place_posts_exactly_once_and_returns_the_location_id():
    s = Session(Response(201, {"Location": "/accounts/HASH/orders/1007803091832"}))
    assert place(s, "HASH", ORDER) == Placement(1007803091832)
    assert len(s.calls) == 1 and s.calls[0][0].endswith(ORDERS_PATH.format("HASH"))


def test_a_clean_refusal_is_rejected_and_posts_once():
    s = Session(Response(400))
    with pytest.raises(OrderRejectedError):
        place(s, "HASH", ORDER)
    assert len(s.calls) == 1


@pytest.mark.parametrize("bad", [Response(408), Response(503), TimeoutError("t")])
def test_ambiguity_raises_and_never_retries(bad):
    s = Session(bad, Response(201))   # a second response is available; it must not be used
    with pytest.raises(AmbiguousOutcomeError):
        place(s, "HASH", ORDER)
    assert len(s.calls) == 1


def test_preview_hits_the_preview_path_only():
    s = Session(Response(200))
    preview(s, "HASH", ORDER)
    assert s.calls[0][0].endswith(PREVIEW_PATH.format("HASH"))
    assert not s.calls[0][0].endswith("/orders")


def test_the_account_hash_never_appears_in_an_error(monkeypatch):
    s = Session(Response(400))
    with pytest.raises(OrderRejectedError) as exc:
        place(s, "SECRETHASH1234", ORDER)
    assert "SECRETHASH1234" not in str(exc.value)
```

Move `tests/test_post_once.py` to `tests/brokers/test_post_once.py` and repoint its import to `investbot.brokers.schwab.orders`.

- [ ] **Step 2: Run to verify failure** — `ModuleNotFoundError`.

- [ ] **Step 3: Create `brokers/schwab/orders.py`**

Move `post_once`, `extract_order_id`, `_ORDER_LOCATION`, `PREVIEW_PATH`, `ORDERS_PATH` verbatim from `execute.py`, replacing the inline status logic in `post_once` with `classify()`:

```python
"""The Schwab order path. One POST per call, never retried.

Rules 1-4 from Broker.place_order's docstring are enforced here. The
retrying GET helper in transport.py must never be used for a POST."""
import re

from ...errors import AmbiguousOutcomeError, OrderRejectedError
from ..http import classify
from ..protocol import PlaceableOrder, Placement
from .transport import BASE_URL, safe_path

PREVIEW_PATH = "/trader/v1/accounts/{}/previewOrder"
ORDERS_PATH = "/trader/v1/accounts/{}/orders"
_ORDER_LOCATION = re.compile(r"/accounts/\w+/orders/(\d+)")


def to_spec(order: PlaceableOrder) -> dict:
    return {
        "session": "NORMAL",
        "duration": "DAY",
        "orderType": "LIMIT",
        # A string, not a float: a float price reintroduces binary rounding.
        "price": str(order.limit_price),
        "orderLegCollection": [{
            "instruction": order.side,
            "quantity": order.shares,
            "instrument": {"assetType": "EQUITY", "symbol": order.symbol},
        }],
        "orderStrategyType": "SINGLE",
    }


def post_once(session, path: str, payload: dict, *, timeout: float = 30.0):
    """POST exactly once. Never retried, under any circumstance."""
    try:
        response = session.post(BASE_URL + path, json=payload, timeout=timeout)
    except Exception as exc:
        raise AmbiguousOutcomeError(
            f"Order POST to {safe_path(path)} failed without a response "
            f"({type(exc).__name__}: {exc}). The order MAY have been placed. "
            "Not retrying; reconcile against Schwab before acting."
        ) from exc
    outcome = classify(response.status_code)
    if outcome == "placed":
        return response
    if outcome == "rejected":
        raise OrderRejectedError(
            f"Schwab refused the order at {safe_path(path)} with "
            f"{response.status_code}. Nothing was placed."
        )
    raise AmbiguousOutcomeError(
        f"Order POST to {safe_path(path)} returned {response.status_code}. The "
        "order MAY have been placed. Not retrying; reconcile against Schwab."
    )


def extract_order_id(response) -> int | None:
    location = (getattr(response, "headers", None) or {}).get("Location")
    if not location:
        return None
    match = _ORDER_LOCATION.search(location)
    return int(match.group(1)) if match else None


def preview(session, account_hash: str, order: PlaceableOrder) -> None:
    post_once(session, PREVIEW_PATH.format(account_hash), to_spec(order))


def place(session, account_hash: str, order: PlaceableOrder) -> Placement:
    response = post_once(session, ORDERS_PATH.format(account_hash), to_spec(order))
    return Placement(order_id=extract_order_id(response))
```

- [ ] **Step 4: Strip `orders.py` down**

In `src/investbot/orders.py`: delete the local `PlaceableOrder` dataclass and `from .market import TradableQuote`; add `from .brokers.protocol import PlaceableOrder, TradableQuote`; `build()` returns `PlaceableOrder(symbol=..., side=..., shares=..., limit_price=...)` with no `spec`. In `tests/test_orders.py` delete every assertion on `.spec[...]` — the spec is now asserted in `tests/brokers/test_schwab_orders.py`. Keep `checked_limit`, `whole_shares`, `limit_price_for`, `MUTUAL_FUND_TYPES`, `PLACEABLE_ASSET_TYPES` where they are.

- [ ] **Step 5: Run** — `uv run pytest tests/brokers tests/test_orders.py -q` PASS. Full suite: `execute.py` is now import-broken (its `post_once` moved) — proceed straight to Task 2.8–2.10 and commit once the suite is green. If you must stop, `git stash` rather than commit red.

### Task 2.8: `SchwabBroker`, `load_broker`, and `Settings.broker`

**Files:**
- Modify: `src/investbot/brokers/schwab/__init__.py` — `SchwabBroker`
- Modify: `src/investbot/brokers/__init__.py` — `REGISTRY`, `load_broker`
- Modify: `src/investbot/brokers/protocol.py` — `TokenStatus` moves here from `schwab/auth.py`
- Modify: `src/investbot/config.py` — `broker: str = "schwab"`
- Delete: `src/investbot/client.py`; move `tests/test_client.py` → `tests/brokers/test_schwab_broker.py`

**Interfaces:**
- Produces:

```python
# brokers/__init__.py
REGISTRY: dict[str, Callable[[Settings], Broker]] = {"schwab": SchwabBroker.from_settings, "fake": FakeBroker.from_settings}
def load_broker(settings: Settings) -> Broker   # raises InvestbotError naming REGISTRY keys on an unknown name

# brokers/schwab/__init__.py
class SchwabBroker:
    def __init__(self, schwab_client, session=None)
    @classmethod
    def from_settings(cls, settings) -> "SchwabBroker"
    # the nine Broker methods
```

- [ ] **Step 1: Tests**

`tests/brokers/test_schwab_broker.py` — port `tests/test_client.py`'s tests to the new names (`get_accounts`→`accounts`, `get_account_refs`→`account_refs`, `get_quotes`→`quotes` returning `dict[str, TradableQuote]`, `get_orders`→`orders` returning `OrderRecord`s, `get_transactions`→`transactions` returning `Trade`s), plus:

```python
def test_every_read_checks_token_freshness_first(monkeypatch):
    """An expired token must never produce a half-completed operation."""
    calls = []
    monkeypatch.setattr("investbot.brokers.schwab.ensure_fresh", lambda c: calls.append("fresh"))
    broker = SchwabBroker(schwab_client=object(), session=FakeSession({...}))
    broker.accounts()
    assert calls == ["fresh"]


def test_quotes_are_keyed_by_symbol_and_skip_unquotable_ones():
    """Schwab reports unquotable symbols under an `errors` key rather than
    failing; they simply do not appear in the result."""
```

And `tests/brokers/test_registry.py`:

```python
from investbot.brokers import REGISTRY, load_broker
from investbot.errors import InvestbotError

def test_schwab_is_registered():
    assert "schwab" in REGISTRY

def test_unknown_broker_names_the_choices(monkeypatch):
    settings = SimpleNamespace(broker="etrade")
    with pytest.raises(InvestbotError, match="schwab"):
        load_broker(settings)

def test_settings_default_to_schwab():
    from investbot.config import Settings
    assert Settings.model_fields["broker"].default == "schwab"
```

- [ ] **Step 2: Implement `SchwabBroker`**

`src/investbot/brokers/schwab/__init__.py`:

```python
"""The Schwab connector. Everything Schwab-specific is in this package."""
import datetime as dt
from typing import Sequence

from ...models import Account, AccountRef
from ...redact import redact_payload
from ..protocol import (
    MarketHours, OrderRecord, PlaceableOrder, Placement, TokenStatus, Trade, TradableQuote,
)
from . import orders as _orders
from .auth import ensure_fresh, load_client, session_of, token_status
from .parse import (
    parse_account_numbers, parse_accounts, parse_hours, parse_orders,
    parse_tradable_quote, parse_transactions,
)
from .transport import get_json

UTC = dt.timezone.utc
#: Schwab rejects orders and transactions queries reaching back beyond 60 days.
MAX_LOOKBACK = dt.timedelta(days=59)
DATE_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
MARKET_HOURS_PATH = "/marketdata/v1/markets"


class SchwabBroker:
    def __init__(self, schwab_client, session=None):
        self._schwab = schwab_client
        self._session = session or session_of(schwab_client)

    @classmethod
    def from_settings(cls, settings) -> "SchwabBroker":
        return cls(load_client(settings))

    def _get(self, path, params=None):
        ensure_fresh(self._schwab)
        return get_json(self._session, path, params)

    def _range(self, since: dt.date) -> dict:
        end = dt.datetime.now(UTC)
        start = max(dt.datetime.combine(since, dt.time.min, tzinfo=UTC), end - MAX_LOOKBACK)
        return start.strftime(DATE_FORMAT), end.strftime(DATE_FORMAT)

    def token_status(self) -> TokenStatus:
        return token_status(self._schwab)

    def accounts(self) -> list[Account]:
        return parse_accounts(self._get("/trader/v1/accounts", {"fields": "positions"}))

    def account_refs(self) -> list[AccountRef]:
        return parse_account_numbers(self._get("/trader/v1/accounts/accountNumbers"))

    def quotes(self, symbols: Sequence[str]) -> dict[str, TradableQuote]:
        if not symbols:
            return {}
        payload = self._get("/marketdata/v1/quotes", {"symbols": ",".join(sorted(set(symbols)))})
        out: dict[str, TradableQuote] = {}
        for symbol in symbols:
            entry = payload.get(symbol)
            if entry is None:
                continue          # unquotable symbols sit under `errors`; absent here
            try:
                out[symbol] = parse_tradable_quote(symbol, entry)
            except Exception:
                continue          # a malformed entry is "no quote", refused upstream
        return out

    def market_hours(self, day: dt.date) -> MarketHours | None:
        payload = self._get(MARKET_HOURS_PATH, {"markets": "equity", "date": day.isoformat()})
        return parse_hours(payload, day)

    def orders(self, account: AccountRef, *, since: dt.date) -> list[OrderRecord]:
        start, end = self._range(since)
        payload = self._get(f"/trader/v1/accounts/{account.hash_value}/orders",
                            {"fromEnteredTime": start, "toEnteredTime": end})
        return parse_orders(redact_payload(payload))

    def transactions(self, account: AccountRef, *, since: dt.date) -> list[Trade]:
        start, end = self._range(since)
        payload = self._get(f"/trader/v1/accounts/{account.hash_value}/transactions",
                            {"types": "TRADE", "startDate": start, "endDate": end})
        return parse_transactions(redact_payload(payload))

    def preview_order(self, account: AccountRef, order: PlaceableOrder) -> None:
        ensure_fresh(self._schwab)
        _orders.preview(self._session, account.hash_value, order)

    def place_order(self, account: AccountRef, order: PlaceableOrder) -> Placement:
        ensure_fresh(self._schwab)
        return _orders.place(self._session, account.hash_value, order)
```

Move the `TokenStatus` dataclass from `brokers/schwab/auth.py` into `brokers/protocol.py` (auth.py imports it back from there). Delete `client.py`; `git rm tests/test_client.py` after porting.

`src/investbot/brokers/__init__.py`:

```python
from typing import Callable

from ..errors import InvestbotError
from .protocol import Broker

REGISTRY: dict[str, Callable] = {}


def _register_defaults() -> None:
    from .fake import FakeBroker        # Task 2.9
    from .schwab import SchwabBroker
    REGISTRY.setdefault("schwab", SchwabBroker.from_settings)
    REGISTRY.setdefault("fake", FakeBroker.from_settings)


def load_broker(settings) -> Broker:
    """The one broker this installation talks to, by `Settings.broker`."""
    _register_defaults()
    name = getattr(settings, "broker", "schwab")
    try:
        return REGISTRY[name](settings)
    except KeyError:
        raise InvestbotError(
            f"Unknown broker {name!r}. Registered: {sorted(REGISTRY)}. "
            "Set BROKER in .env, or add a connector to brokers.REGISTRY."
        ) from None
```

Add to `config.py` `Settings`: `broker: str = "schwab"` and to `.env.example`: `# BROKER=schwab`.

- [ ] **Step 3: Repoint `cli/__init__.py::_client`** to `_broker()`:

```python
def _broker():
    return load_broker(_settings())
```

and every `_cli._client()` call in the subcommand modules to `_cli._broker()`, with method renames (`get_accounts`→`accounts`, `get_account_refs`→`account_refs`, `get_quotes`→`quotes`, `get_orders`→`orders`, `get_transactions`→`transactions`, `token_status` unchanged). Tests that patch `cli._client` patch `cli._broker` — update `tests/test_cli_harvest.py`, `tests/test_cli_live_quantities.py`, `tests/test_cli_read.py`, `tests/test_cli_goals.py` (the `SimpleNamespace(get_accounts=...)` fakes become `SimpleNamespace(accounts=...)`).

- [ ] **Step 4: Run** — `uv run pytest -q`. Still red on `execute.py`/`mcp_server.py`; continue.

### Task 2.9: `FakeBroker`

**Files:**
- Create: `src/investbot/brokers/fake.py`
- Test: `tests/brokers/test_fake.py`

**Interfaces:**
- Produces:

```python
class FakeBroker:
    def __init__(self, *, accounts=(), refs=(), quotes=None, hours=None, orders=(), trades=(),
                 place_outcome="placed", now=None)
    @classmethod
    def from_settings(cls, settings) -> "FakeBroker"     # empty broker; for load_broker
    placements: list[tuple[AccountRef, PlaceableOrder]]  # what place_order was asked to do
    previews:   list[tuple[AccountRef, PlaceableOrder]]
    # the nine Broker methods
```

`place_outcome` is `"placed"` (returns `Placement(next id)`), `"rejected"` (raises `OrderRejectedError`), or `"ambiguous"` (raises `AmbiguousOutcomeError`), applied to every call.

- [ ] **Step 1: Tests**

```python
"""FakeBroker is the second implementation of Broker. It exists so the
interface is never shaped by Schwab alone, and so every test in the suite
runs against a broker that is deterministic and offline."""
from investbot.brokers.fake import FakeBroker
from investbot.brokers.protocol import Broker, PlaceableOrder, Placement

def test_fake_broker_satisfies_the_protocol():
    assert isinstance(FakeBroker(), Broker)     # Broker is runtime_checkable; add the decorator

def test_place_records_what_it_was_asked_and_returns_sequential_ids():
    b = FakeBroker(refs=[REF])
    assert b.place_order(REF, ORDER) == Placement(1)
    assert b.place_order(REF, ORDER) == Placement(2)
    assert b.placements == [(REF, ORDER), (REF, ORDER)]

def test_preview_never_records_a_placement():
    b = FakeBroker(refs=[REF]); b.preview_order(REF, ORDER)
    assert b.placements == [] and b.previews == [(REF, ORDER)]

def test_rejected_and_ambiguous_outcomes_raise_the_right_errors():
    with pytest.raises(OrderRejectedError): FakeBroker(place_outcome="rejected").place_order(REF, ORDER)
    with pytest.raises(AmbiguousOutcomeError): FakeBroker(place_outcome="ambiguous").place_order(REF, ORDER)

def test_quotes_return_only_symbols_it_has():
    b = FakeBroker(quotes={"TIP": QUOTE})
    assert b.quotes(["TIP", "VSGX"]) == {"TIP": QUOTE}

def test_hours_default_to_a_regular_session_around_now():
    """A fresh FakeBroker is open for business, so a test that does not
    care about hours does not have to set them."""
    now = dt.datetime(2026, 9, 2, 15, 0, tzinfo=UTC)
    h = FakeBroker(now=now).market_hours(now.date())
    assert h.open <= now <= h.close
```

- [ ] **Step 2: Implement**

```python
"""An in-memory Broker. Deterministic, offline, and the second
implementation of the interface -- see the spec on why that matters."""
import datetime as dt
import itertools
from typing import Sequence

from ..errors import AmbiguousOutcomeError, OrderRejectedError
from ..models import Account, AccountRef
from .protocol import (
    MarketHours, OrderRecord, PlaceableOrder, Placement, TokenStatus, Trade, TradableQuote,
)

UTC = dt.timezone.utc


class FakeBroker:
    def __init__(self, *, accounts=(), refs=(), quotes=None, hours=None,
                 orders=(), trades=(), place_outcome="placed", now=None):
        self._accounts, self._refs = list(accounts), list(refs)
        self._quotes = dict(quotes or {})
        self._now = now or dt.datetime.now(UTC)
        self._hours = hours
        self._orders, self._trades = list(orders), list(trades)
        self._outcome = place_outcome
        self._ids = itertools.count(1)
        self.placements: list[tuple[AccountRef, PlaceableOrder]] = []
        self.previews: list[tuple[AccountRef, PlaceableOrder]] = []

    @classmethod
    def from_settings(cls, settings) -> "FakeBroker":
        return cls()

    def token_status(self) -> TokenStatus:
        return TokenStatus(expires_at=self._now + dt.timedelta(days=7), is_expired=False)

    def accounts(self) -> list[Account]:
        return list(self._accounts)

    def account_refs(self) -> list[AccountRef]:
        return list(self._refs)

    def quotes(self, symbols: Sequence[str]) -> dict[str, TradableQuote]:
        return {s: self._quotes[s] for s in symbols if s in self._quotes}

    def market_hours(self, day: dt.date) -> MarketHours | None:
        if self._hours is not None:
            return self._hours
        start = dt.datetime.combine(day, dt.time(13, 30), tzinfo=UTC)
        return MarketHours(open=start, close=start + dt.timedelta(hours=6, minutes=30))

    def orders(self, account: AccountRef, *, since: dt.date) -> list[OrderRecord]:
        return [o for o in self._orders if o.entered is None or o.entered >= since]

    def transactions(self, account: AccountRef, *, since: dt.date) -> list[Trade]:
        return [t for t in self._trades if t.trade_date >= since]

    def preview_order(self, account: AccountRef, order: PlaceableOrder) -> None:
        self.previews.append((account, order))
        if self._outcome == "rejected":
            raise OrderRejectedError("fake: preview rejected")

    def place_order(self, account: AccountRef, order: PlaceableOrder) -> Placement:
        if self._outcome == "rejected":
            raise OrderRejectedError("fake: rejected")
        if self._outcome == "ambiguous":
            raise AmbiguousOutcomeError("fake: ambiguous")
        self.placements.append((account, order))
        return Placement(order_id=next(self._ids))
```

Add `@runtime_checkable` to `Broker` in `protocol.py` (`from typing import Protocol, runtime_checkable`). Adjust `TokenStatus`'s constructor to whatever its real fields are after the move in Task 2.8.

- [ ] **Step 3: Run** — `uv run pytest tests/brokers -q` PASS.

### Task 2.10: `execute_orders` takes a `Broker`

**Files:**
- Modify: `src/investbot/execute.py`, `src/investbot/cli/trade.py`, `tests/test_execute_pipeline.py`, `tests/test_cli_place.py`, `tests/test_cli_execute.py`, `tests/test_execution_errors.py`

**Interfaces:**
- Produces:

```python
def execute_orders(
    proposals, *, broker: Broker, account: Account, account_ref: AccountRef,
    limits, live: bool, max_orders: int, audit, now: dt.datetime | None = None,
) -> ExecutionReport
```

It fetches quotes for the proposals' symbols, market hours for `now.date()`, and open orders since `now.date()` from `broker`. Everything else in the pipeline is unchanged.

- [ ] **Step 1: Rewrite the pipeline test harness**

In `tests/test_execute_pipeline.py`, replace `Session`, `quotes()`, `OPEN_HOURS` and `run()` with:

```python
from investbot.brokers.fake import FakeBroker
from investbot.brokers.protocol import OrderRecord, TradableQuote
from investbot.models import AccountRef

REF = AccountRef(accountNumber="123456789", hashValue="HASH")

def quote(symbol="VTI", bid="100.00", ask="100.10", age=0):
    return TradableQuote(symbol, Decimal(bid), Decimal(ask), NOW - dt.timedelta(seconds=age))

def run(proposals, *, tmp_path, broker=None, live=False, lim=None, acct=None, max_orders=10):
    return execute_orders(
        proposals, broker=broker or FakeBroker(quotes={"VTI": quote()}, now=NOW),
        account=acct or account(), account_ref=REF, limits=lim or limits(),
        live=live, max_orders=max_orders, audit=AuditLog(tmp_path / "audit.jsonl"), now=NOW,
    )
```

and port each test: `quote_map=quotes(age=120)` → `broker=FakeBroker(quotes={"VTI": quote(age=120)}, now=NOW)`; `session=session` assertions on `session.placements` → `broker.placements`; the ambiguous-abort test → `FakeBroker(quotes=..., place_outcome="ambiguous")`; the market-closed test → `FakeBroker(hours=MarketHours(NOW + 1h, NOW + 2h))`; open orders → `FakeBroker(orders=[OrderRecord(...)])`.

Run: `uv run pytest tests/test_execute_pipeline.py -q` — FAIL on the signature.

- [ ] **Step 2: Rewrite `execute_orders`**

Replace the signature and the three fetches; the body stays:

```python
def execute_orders(proposals, *, broker, account, account_ref, limits, live, max_orders, audit, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    today = now.date()
    armed = is_armed(limits, live)
    audit.record("run_start", account=account.account_number, armed=armed,
                 proposals=len(proposals), max_orders=max_orders)

    try:
        assert_market_open(broker.market_hours(today), now=now)
    except MarketClosedError as exc:
        audit.record("aborted", reason=str(exc))
        return ExecutionReport(aborted=True, abort_reason=str(exc), armed=armed)

    quotes = broker.quotes([p.symbol for p in proposals])
    open_orders = broker.orders(account_ref, since=today)
    gate = RiskGate(limits)
    outcomes: list[Outcome] = []
    orders_today = len(placed_today(open_orders, today))
    accepted = 0

    for proposal in proposals:
        # ... unchanged down to the quote step, which becomes:
        quote = quotes.get(symbol)
        if quote is None:
            note("refused", "no quote available"); continue
        try:
            quote = validate_quote(quote, now=now, max_age=dt.timedelta(seconds=limits.max_quote_age_s))
        except StaleQuoteError as exc:
            note("refused", str(exc)); continue
        # ... spread, build, gate, duplicate unchanged ...
        try:
            broker.preview_order(account_ref, placeable)
        except OrderRejectedError as exc:
            note("refused", f"preview rejected: {exc}"); continue
        except AmbiguousOutcomeError as exc:
            audit.record("aborted", reason=str(exc))
            return ExecutionReport(tuple(outcomes), True, str(exc), armed)

        if not armed:
            note("would_place", ...); accepted += 1; orders_today += 1; continue

        audit.record("placing", symbol=symbol, side=side, shares=placeable.shares,
                     limit_price=placeable.limit_price)
        try:
            placement = broker.place_order(account_ref, placeable)
        except OrderRejectedError as exc:
            note("refused", f"rejected: {exc}"); continue
        except AmbiguousOutcomeError as exc:
            audit.record("aborted", reason=str(exc))
            return ExecutionReport(tuple(outcomes), True, str(exc), armed)

        note("placed", f"{side} {placeable.shares} @ {placeable.limit_price}",
             order_id=placement.order_id, notional=placeable.notional)
        accepted += 1; orders_today += 1
```

Delete the now-unused imports (`post_once`, `extract_order_id`, `PREVIEW_PATH`, `ORDERS_PATH`, `BASE_URL`, `safe_path`, `re`). `execute.py` imports only `..brokers.protocol` from the brokers package — a boundary test in Task 2.14 asserts it.

- [ ] **Step 3: Rewire `cli/trade.py`**

`_execution_inputs` shrinks to:

```python
def _execution_inputs(policy, policy_path, proposals=None) -> dict:
    broker = _cli._broker()
    accounts = broker.accounts()
    refs = {r.account_number[-4:]: r for r in broker.account_refs()}
    account = max(accounts, key=lambda a: a.balances.liquidation_value)
    ref = refs.get(account.account_number[-4:])
    if ref is None:
        typer.echo("Could not resolve the account reference for the target account.")
        raise typer.Exit(1)
    if proposals is None:
        proposals = rebalance.propose(state_from_account(account, as_of=_dt.date.today()), policy)
    return {"broker": broker, "account": account, "account_ref": ref, "proposals": proposals}
```

`place` sizes its orders from `broker.quotes([r.symbol for r in requests])` (a `dict[str, TradableQuote]`) — `_price_for` becomes:

```python
def _price_for(request, quotes: dict[str, TradableQuote], max_age) -> Decimal | None:
    if request.limit is not None:
        return request.limit
    quote = quotes.get(request.symbol)
    if quote is None:
        return None
    try:
        validate_quote(quote, max_age=max_age)
    except StaleQuoteError:
        return None
    return limit_price_for(request.side, quote)
```

`orders` (the command) becomes `for ref in broker.account_refs(): for rec in broker.orders(ref, since=today - 59d): print(...)` over `OrderRecord`s. Update `tests/test_cli_place.py` and `tests/test_cli_execute.py`: their `_execution_inputs` fakes return `{"broker": FakeBroker(quotes=...), "account": ..., "account_ref": REF, "proposals": []}`.

- [ ] **Step 4: Run** — `uv run pytest -q`. Expected green except `mcp_server` and `sync`; continue.

### Task 2.11: `sync` consumes `Trade`s; move `imports.py`

**Files:**
- Modify: `src/investbot/sync.py` — delete `trades_from_transactions`; add `rows_from_trades(trades, *, account) -> list[TransactionRow]`.
- Modify: `src/investbot/cli/tax.py::sync` — `broker.transactions(ref, since=...)` then `rows_from_trades`.
- Move: `src/investbot/imports.py` → `src/investbot/brokers/schwab/exports.py`; repoint `cli/tax.py`, `cli/plan.py`, tests.
- Modify: `tests/test_sync.py` — the transaction-parsing tests moved to `tests/brokers/test_schwab_parse.py` in Task 2.4; the remaining tests build `Trade`s.

- [ ] **Step 1: Test `rows_from_trades`**

```python
def test_rows_carry_the_account_and_map_side_to_action():
    t = Trade("1", "XLK", "", "Sell", Decimal("500"), Decimal("180"), Decimal("2.1"),
              Decimal("89997.90"), dt.date(2026, 8, 24))
    (row,) = rows_from_trades([t], account="6789")
    assert row.account == "6789" and row.action == "Sell" and row.external_id == "1"
```

- [ ] **Step 2: Implement** — a one-to-one mapping into `TransactionRow(account=, trade_date=, action=side, symbol=, description=, quantity=, price=, fees=, amount=, external_id=)`.

- [ ] **Step 3: `git mv src/investbot/imports.py src/investbot/brokers/schwab/exports.py`**, fix its relative imports (`from .ledger` → `from ...ledger`, etc.), repoint importers, and add to its docstring: *"Schwab's CSV export formats. Another connector needs its own; there is no live-API equivalent for lot-level basis at any broker."*

- [ ] **Step 4: Run** — `uv run pytest -q`; commit if green: `git commit -am "refactor: sync consumes Trade; Schwab CSV importers move under brokers/schwab/exports.py"`.

### Task 2.12: `mcp_server.py` uses `load_broker`

- [ ] Replace `_get_client()` with `_get_broker()` returning `load_broker(load_settings())`; rename method calls (`get_accounts`→`accounts`, `get_quotes`→`quotes` — note quotes now returns `dict[str, TradableQuote]`, so the `get_quotes` tool renders `bid`/`ask`/`quote_time` from it). Update `tests/test_mcp_server.py` fakes. Run the suite. Commit: `git commit -am "refactor(mcp): broker via load_broker"`.

### Task 2.13: Delete the last Schwab-isms outside `brokers/schwab/`

- [ ] `grep -rnE 'longQuantity|assetType|quoteTime|orderLegCollection|transferItems|enteredTime|/trader/v1|/marketdata/v1' src/investbot --include=*.py | grep -v brokers/schwab`. Every hit must go: `models.py`'s pydantic aliases are the one permitted exception (they are how the Schwab parser constructs the models) — mark that block with `# Schwab wire aliases; see brokers/schwab/parse.py` so the boundary test can allow it. Anything else moves to `parse.py`.

### Task 2.14: Boundary tests, rewritten

**Files:** `tests/test_boundaries.py`

- [ ] Replace `test_only_execute_may_post` with:

```python
def test_write_verbs_exist_only_under_brokers():
    """Placement is confined to connector packages, one auditable directory."""
    offenders = []
    for path in SRC.rglob("*.py"):
        if "brokers" in path.parts:
            continue
        code = _code_only(path.read_text())
        for verb in ("session.post(", ".post(", "place_order(session"):
            if verb in code:
                offenders.append(f"{path.relative_to(SRC)}:{verb}")
    assert offenders == [], offenders


def test_no_connector_place_order_contains_a_loop():
    """Rule 1 of the place_order contract. A loop around the POST is how a
    double-execution gets written."""
    offenders = []
    for path in (SRC / "brokers").rglob("*.py"):
        text = path.read_text()
        for name in ("def place_order(", "def place(", "def post_once("):
            if name not in text:
                continue
            start = text.index(name)
            end = text.find("\ndef ", start + 1)
            body = text[start:end if end != -1 else None]
            if re.search(r"^\s+(for|while)\s", body, re.MULTILINE) or "get_json" in body:
                offenders.append(f"{path.relative_to(SRC)}:{name}")
    assert offenders == [], offenders


def test_execute_imports_only_the_protocol():
    text = (SRC / "execute.py").read_text()
    assert "brokers.protocol" in text
    assert "brokers.schwab" not in text and "brokers.fake" not in text


def test_callers_select_the_broker_through_load_broker():
    """cli/ and mcp_server never name a connector; selection is config."""
    for path in [*(SRC / "cli").glob("*.py"), SRC / "mcp_server.py"]:
        assert "brokers.schwab" not in path.read_text(), path.name


SCHWAB_WIRE = ("longQuantity", "quoteTime", "orderLegCollection", "transferItems",
               "enteredTime", "/trader/v1", "/marketdata/v1")


def test_schwab_wire_format_stays_in_the_connector():
    offenders = []
    for path in SRC.rglob("*.py"):
        if "schwab" in path.parts or path.name == "models.py":
            continue
        for marker in SCHWAB_WIRE:
            if marker in path.read_text():
                offenders.append(f"{path.relative_to(SRC)}:{marker}")
    assert offenders == [], offenders
```

Keep `test_execute_never_calls_the_retrying_transport_helper` but point it at `brokers/schwab/orders.py`. Delete `test_post_once_has_no_loop` (superseded).

- [ ] Run the suite. Commit: `git commit -am "test(boundaries): the seam's invariants"`.

### Task 2.15: The conformance suite

**Files:**
- Create: `tests/brokers/conformance.py`

- [ ] **Step 1: Write it**

```python
"""Every registered connector must pass these. A connector is added to
CONNECTORS below; a PR that adds one to brokers.REGISTRY without adding it
here fails test_every_registered_connector_is_covered.

Each entry is a factory taking a `transport_outcome` in
{"placed", "rejected", "ambiguous", "timeout"} and returning a Broker whose
place_order will meet that outcome. For SchwabBroker the factory injects a
counting fake HTTP session; for FakeBroker it sets place_outcome.
"""
import datetime as dt
from decimal import Decimal

import pytest

from investbot import brokers
from investbot.brokers.fake import FakeBroker
from investbot.brokers.protocol import Broker, PlaceableOrder, Placement
from investbot.brokers.schwab import SchwabBroker
from investbot.errors import AmbiguousOutcomeError, OrderRejectedError
from investbot.models import AccountRef

REF = AccountRef(accountNumber="123456789", hashValue="HASH")
ORDER = PlaceableOrder("VTI", "BUY", 1, Decimal("100.00"))


class CountingSession:
    def __init__(self, outcome):
        self.outcome, self.posts, self.urls = outcome, 0, []

    def post(self, url, json=None, timeout=None):
        self.posts += 1
        self.urls.append(url)
        if self.outcome == "timeout":
            raise TimeoutError("simulated")
        status = {"placed": 201, "rejected": 400, "ambiguous": 503}[self.outcome]
        headers = {"Location": "/accounts/HASH/orders/7"} if status == 201 else {}
        return type("R", (), {"status_code": status, "headers": headers})()


def schwab(outcome):
    session = CountingSession(outcome)
    broker = SchwabBroker(schwab_client=object(), session=session)
    broker._test_session = session          # so tests can count
    return broker


def fake(outcome):
    b = FakeBroker(refs=[REF], place_outcome="ambiguous" if outcome == "timeout" else outcome)
    return b


CONNECTORS = {"schwab": schwab, "fake": fake}


def posts(broker) -> int:
    if hasattr(broker, "_test_session"):
        return broker._test_session.posts
    return len(broker.placements)


@pytest.fixture(autouse=True)
def _no_token_check(monkeypatch):
    monkeypatch.setattr("investbot.brokers.schwab.ensure_fresh", lambda c: None)


@pytest.mark.parametrize("name", CONNECTORS)
def test_satisfies_the_protocol(name):
    assert isinstance(CONNECTORS[name]("placed"), Broker)


@pytest.mark.parametrize("name", CONNECTORS)
def test_place_attempts_exactly_once_on_success(name):
    b = CONNECTORS[name]("placed")
    assert isinstance(b.place_order(REF, ORDER), Placement)
    assert posts(b) == 1


@pytest.mark.parametrize("name", CONNECTORS)
def test_a_clean_refusal_raises_rejected_and_attempts_once(name):
    b = CONNECTORS[name]("rejected")
    with pytest.raises(OrderRejectedError):
        b.place_order(REF, ORDER)
    assert posts(b) <= 1


@pytest.mark.parametrize("name", CONNECTORS)
@pytest.mark.parametrize("outcome", ["ambiguous", "timeout"])
def test_an_unknown_outcome_raises_ambiguous_and_never_retries(name, outcome):
    b = CONNECTORS[name](outcome)
    with pytest.raises(AmbiguousOutcomeError):
        b.place_order(REF, ORDER)
    assert posts(b) <= 1


@pytest.mark.parametrize("name", CONNECTORS)
def test_preview_never_places(name):
    """Whatever a connector does on preview, no order may result."""
    b = CONNECTORS[name]("placed")
    b.preview_order(REF, ORDER)
    if hasattr(b, "placements"):                       # FakeBroker
        assert b.placements == []
    else:                                              # SchwabBroker
        assert all(not u.rstrip("/").endswith("/orders") for u in b._test_session.urls)


def test_every_registered_connector_is_covered():
    brokers._register_defaults()
    assert set(brokers.REGISTRY) == set(CONNECTORS), (
        "a connector was registered without conformance coverage"
    )
```

- [ ] **Step 2: Run** `uv run pytest tests/brokers/conformance.py -v` — all PASS. If `FakeBroker` or `SchwabBroker` fails a case, fix the connector, not the test.

- [ ] **Step 3: Commit** `git add -A && git commit -m "test(brokers): conformance suite every connector must pass"`

### Task 2.16: Documentation for the seam

**Files:**
- Create: `docs/CONNECTORS.md`
- Modify: `README.md` (layout block; "This is a Schwab tool" paragraph), `CLAUDE.md` (the invariants naming `auth.py`, `execute.py`, `imports.py`), `docs/ROADMAP.md` (move broker abstraction from *decided against* to *done*), `CONTRIBUTING.md` (invariant list), `docs/SAFETY.md` (§0 and §13 name the new paths)

- [ ] **Step 1: Write `docs/CONNECTORS.md`**

```markdown
# Writing a broker connector

investbot talks to one brokerage through `investbot.brokers.protocol.Broker`.
Schwab is the reference connector; `FakeBroker` is the in-memory one the
tests use. To add yours:

1. Create `src/investbot/brokers/<name>/` with an `__init__.py` exposing a
   class with the nine `Broker` methods and a `from_settings(settings)`
   classmethod.
2. Map your broker's types onto investbot's vocabulary:
   asset types `EQUITY | COLLECTIVE_INVESTMENT | FIXED_INCOME | MUTUAL_FUND | OPTION`;
   order statuses in `protocol.ORDER_STATUSES`; sides `BUY | SELL` on orders
   and `Buy | Sell` on trades.
3. Register it: one line in `brokers/__init__.py::_register_defaults`.
4. Add a factory to `tests/brokers/conformance.py::CONNECTORS`. The suite
   will not pass until your connector does; that is the point.
5. If your broker offers CSV exports, write importers under your package
   the way `schwab/exports.py` does. They are yours; nothing generic
   consumes them.

## The rule that matters

`place_order` attempts exactly once. It returns `Placement` on unambiguous
success, raises `OrderRejectedError` on an unambiguous refusal, and raises
`AmbiguousOutcomeError` for everything else. No retry, ever: most brokers
have no idempotency key, and a retried POST is a double execution. If your
transport is HTTP, use `brokers.http.classify` for the status codes; if it
is not, apply the same three-way split.

A boundary test scans every connector's `place_order` for a loop. The
conformance suite counts attempts. Both will fail your PR before a human
reads it.

## What the connector does not do

It does not decide whether to trade, size an order, check a limit, or
touch the ledger. `execute.py` does all of that against the Protocol and
aborts the run on an ambiguous outcome. Your connector's job is to speak
your broker's wire format and be honest about what happened.
```

- [ ] **Step 2: Update the five existing docs** — every path in the "invariants" lists: `auth.py` → `brokers/schwab/auth.py`; "only `execute.py` may POST" → "write verbs only under `brokers/`"; `imports.py` → `brokers/schwab/exports.py`; README's "This is a Schwab tool" paragraph becomes *"Schwab is the reference connector; see docs/CONNECTORS.md to add another."* and the layout block lists `brokers/`.

- [ ] **Step 3: Sweep and commit**

```bash
uv run python scripts/sweep_private_data.py && uv run pytest -q
git add -A && git commit -m "docs: the broker seam -- CONNECTORS.md, invariants repointed, roadmap updated

Phase 2 complete."
```

---

## Phase 3 — Roadmap items, built against the seam

Each item is independent of the others and each is written against `Broker` only. Order given is by value; they can be reordered.

### Task 3.1: Fill tracking — the `placements` table

**Files:**
- Modify: `src/investbot/ledger.py` — schema, `_ADDED_COLUMNS`, three methods
- Test: `tests/test_ledger_placements.py`

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True)
class PlacementRow:
    run_id: str; account: str; symbol: str; side: str; shares: int
    limit_price: Decimal; order_id: int | None; placed_at: dt.datetime
    status: str            # "PLACED" until reconciled; then an ORDER_STATUSES value
    settled_at: dt.datetime | None

Ledger.record_placement(row: PlacementRow) -> None       # refuses a full account number
Ledger.unsettled_placements() -> list[PlacementRow]      # settled_at IS NULL
Ledger.settle_placement(order_id: int, *, status: str, settled_at: dt.datetime) -> bool
```

- [ ] **Step 1: Failing tests**

```python
"""Placements outlive the process and the day. The broker's order list is
the same-day duplicate check; this table is the multi-day one, and the
record the reconciliation step settles against."""
import datetime as dt
from decimal import Decimal

import pytest

from investbot.ledger import Ledger, PlacementRow

NOW = dt.datetime(2026, 9, 2, 17, 4, tzinfo=dt.timezone.utc)


def row(**kw):
    base = dict(run_id="abc", account="6789", symbol="TIP", side="BUY", shares=3,
                limit_price=Decimal("106.83"), order_id=1007, placed_at=NOW,
                status="PLACED", settled_at=None)
    return PlacementRow(**{**base, **kw})


def test_a_placement_round_trips_with_money_as_decimal(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        led.record_placement(row())
        (got,) = led.unsettled_placements()
    assert got.limit_price == Decimal("106.83") and isinstance(got.limit_price, Decimal)
    assert got.order_id == 1007 and got.placed_at == NOW


def test_settling_removes_it_from_the_unsettled_set(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        led.record_placement(row())
        assert led.settle_placement(1007, status="FILLED", settled_at=NOW + dt.timedelta(days=1))
        assert led.unsettled_placements() == []


def test_settling_an_unknown_order_is_false_not_an_error(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        assert led.settle_placement(999, status="FILLED", settled_at=NOW) is False


def test_a_full_account_number_is_refused_at_write_time(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        with pytest.raises(ValueError):
            led.record_placement(row(account="123456789"))


def test_the_column_is_added_to_an_older_ledger(tmp_path):
    """CREATE TABLE IF NOT EXISTS never alters an existing table."""
    import sqlite3
    db = tmp_path / "old.db"
    sqlite3.connect(db).executescript("CREATE TABLE placements (run_id TEXT);")
    with Ledger(db) as led:
        led.record_placement(row())      # must not raise on a missing column
```

- [ ] **Step 2: Run** — `ImportError: PlacementRow`.

- [ ] **Step 3: Implement**

Add to `_SCHEMA`:

```sql
CREATE TABLE IF NOT EXISTS placements (
    run_id      TEXT NOT NULL,
    account     TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    side        TEXT NOT NULL,
    shares      INTEGER NOT NULL,
    limit_price TEXT NOT NULL,
    order_id    INTEGER,
    placed_at   TEXT NOT NULL,
    status      TEXT NOT NULL,
    settled_at  TEXT
);
CREATE INDEX IF NOT EXISTS ix_placements_settled ON placements (settled_at);
```

Add every column except `run_id` to `_ADDED_COLUMNS` for the `placements` table, following the existing tuple shape `(table, column, spec)`. Add the dataclass and the three methods; `record_placement` calls the existing `_check_account(row.account)`; `limit_price` stored via `str()`, read via `_money()`; timestamps ISO via `.isoformat()` / `dt.datetime.fromisoformat`.

- [ ] **Step 4: Run and commit** — `git commit -am "feat(ledger): placements table"`.

### Task 3.2: `place` records placements and refuses unsettled duplicates

**Files:**
- Modify: `src/investbot/cli/trade.py::place`
- Test: `tests/test_cli_place.py`

- [ ] **Step 1: Failing tests**

```python
def test_a_placed_order_is_recorded_in_the_ledger(monkeypatch, tmp_path):
    captured = {}
    patch(monkeypatch, captured, report=ExecutionReport(
        outcomes=(Outcome("VSGX", "BUY", "placed", "BUY 108 @ 82.85", order_id=7,
                          notional=Decimal("8947.80")),), armed=True))
    db = tmp_path / "l.db"
    runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), "--live", "--ledger", str(db)])
    with Ledger(db) as led:
        (p,) = led.unsettled_placements()
    assert p.symbol == "VSGX" and p.order_id == 7 and p.status == "PLACED"


def test_an_unsettled_placement_refuses_the_same_order_again(monkeypatch, tmp_path):
    """The broker's list is same-day. Yesterday's fill left in the file is
    placed again unless something remembers."""
    captured = {}
    patch(monkeypatch, captured)
    db = tmp_path / "l.db"
    with Ledger(db) as led:
        led.record_placement(PlacementRow("r", "6789", "VSGX", "BUY", 108, Decimal("82.85"),
                                          7, NOW - dt.timedelta(days=1), "PLACED", None))
    result = runner.invoke(cli.app, ["place", write(tmp_path, ONE_BUY), "--ledger", str(db)])
    assert "VSGX" in result.output and "unsettled" in result.output.lower()
    assert captured.get("proposals", []) == []      # never reached the pipeline
```

`patch()` gains a `report=` kwarg so a test can hand back a `placed` outcome; `place` gains `--ledger` (default `DEFAULT_LEDGER_PATH`).

- [ ] **Step 2: Implement in `place`**

Before sizing: open the ledger, compute `blocked = {(p.symbol, p.side) for p in led.unsettled_placements()}`; for each request whose `(symbol, side)` is in `blocked`, print `REFUSED  {symbol}  unsettled placement from {p.placed_at.date()} (order {p.order_id}); run investbot sync` and drop it. If nothing survives, exit 1. After `execute_orders`, for each outcome with `status == "placed"`, `led.record_placement(PlacementRow(run_id=audit.run_id, account=account.account_number[-4:], symbol=, side=, shares=<from the detail or re-derive from proposals>, limit_price=, order_id=outcome.order_id, placed_at=now, status="PLACED", settled_at=None))`. To get `shares` and `limit_price` cleanly, add both as fields on `Outcome` in `execute.py` (`shares: int | None = None`, `limit_price: Decimal | None = None`) and set them in the `placed` and `would_place` notes.

- [ ] **Step 3: Run and commit** — `git commit -am "feat(place): record placements; refuse an order with one unsettled"`.

### Task 3.3: `orderfile.remove` — delete one `[[order]]` table, keep everything else

**Files:**
- Modify: `src/investbot/orderfile.py`
- Test: `tests/test_orderfile.py`

**Interfaces:**
- Produces: `remove(path, *, symbol: str, side: str, notional: Decimal) -> bool` — removes the first matching table by line range; comments and other tables untouched; `False` if none matched.

- [ ] **Step 1: Failing tests**

```python
TWO = '''# header comment
[[order]]
symbol   = "TIP"
side     = "BUY"
notional = "322.45"
reason   = "proof"

# between
[[order]]
symbol   = "VSGX"
side     = "BUY"
notional = "9000"
# trailing
'''

def test_remove_deletes_only_the_matching_table(tmp_path):
    p = tmp_path / "o.toml"; p.write_text(TWO)
    assert remove(p, symbol="TIP", side="BUY", notional=Decimal("322.45"))
    text = p.read_text()
    assert "# header comment" in text and "# between" in text and "# trailing" in text
    assert "TIP" not in text
    assert [o.symbol for o in parse_orders(text)] == ["VSGX"]


def test_remove_returns_false_when_nothing_matches(tmp_path):
    p = tmp_path / "o.toml"; p.write_text(TWO)
    assert remove(p, symbol="GLDM", side="BUY", notional=Decimal("1")) is False
    assert p.read_text() == TWO


def test_remove_matches_on_all_three_fields(tmp_path):
    """Two TIP buys of different size are different orders."""
    p = tmp_path / "o.toml"; p.write_text(TWO)
    assert remove(p, symbol="TIP", side="BUY", notional=Decimal("999")) is False
```

- [ ] **Step 2: Implement**

```python
def _tables(lines: list[str]) -> list[tuple[int, int]]:
    """(start, end) line ranges of each [[order]] table, end exclusive. A
    table runs from its header to the line before the next header or EOF;
    trailing blank lines and comments belong to the NEXT block, so they
    survive a removal."""
    starts = [i for i, l in enumerate(lines) if l.strip() == "[[order]]"]
    ranges = []
    for n, s in enumerate(starts):
        e = starts[n + 1] if n + 1 < len(starts) else len(lines)
        while e > s + 1 and (not lines[e - 1].strip() or lines[e - 1].lstrip().startswith("#")):
            e -= 1
        ranges.append((s, e))
    return ranges


def remove(path, *, symbol: str, side: str, notional: Decimal) -> bool:
    path = Path(path)
    lines = path.read_text().splitlines(keepends=True)
    for s, e in _tables(lines):
        block = "".join(lines[s:e])
        try:
            (order,) = parse_orders(block)
        except (ValueError, tomllib.TOMLDecodeError):
            continue
        if (order.symbol, order.side, order.notional) == (symbol, side, notional):
            del lines[s:e]
            path.write_text("".join(lines))
            return True
    return False
```

- [ ] **Step 3: Run and commit** — `git commit -am "feat(orderfile): remove one [[order]] table by line range"`.

### Task 3.4: `sync` reconciles placements and clears the file

**Files:**
- Modify: `src/investbot/cli/tax.py::sync`; `src/investbot/sync.py` — `settle_placements(unsettled, records, *, today) -> list[tuple[PlacementRow, str]]`
- Test: `tests/test_sync.py`, `tests/test_cli_harvest.py` (sync command)

- [ ] **Step 1: Failing test for the pure function**

```python
def test_a_filled_order_whose_date_has_passed_settles():
    p = PlacementRow("r", "6789", "VSGX", "BUY", 108, Decimal("82.85"), 7, NOW, "PLACED", None)
    recs = [OrderRecord(7, "VSGX", "BUY", Decimal("108"), "FILLED", NOW.date())]
    assert settle_placements([p], recs, today=NOW.date() + dt.timedelta(days=1)) == [(p, "FILLED")]


def test_a_fill_from_today_does_not_settle_yet():
    """It could still be partially reversed; wait for the date to pass."""
    ...same, today=NOW.date() -> []


def test_a_dead_order_settles_with_its_dead_status():
    ...status "CANCELED" -> [(p, "CANCELED")]


def test_an_order_the_broker_does_not_know_stays_unsettled():
    ... recs=[] -> []
```

- [ ] **Step 2: Implement `settle_placements`** — index `records` by `order_id`; for each unsettled placement with an id, if the record's status is `FILLED` and `record.entered < today`, or in `DEAD_STATUSES`, yield `(placement, status)`.

- [ ] **Step 3: Wire into the `sync` command** — after trades: `unsettled = led.unsettled_placements()`; if any, `records = broker.orders(ref, since=min(p.placed_at.date() for p in unsettled))`; for each `(p, status)` from `settle_placements`: `led.settle_placement(p.order_id, status=status, settled_at=now)`, then `orderfile.remove(orders_path, symbol=p.symbol, side=p.side, notional=p.shares * p.limit_price)` — note the file's `notional` is what the *author* wrote, which rounded down to `shares`; so match the file by `(symbol, side)` and the nearest notional ≥ `shares * limit_price` within one share's price. Implement that as `orderfile.remove_nearest(path, *, symbol: str, side: str, at_least: Decimal, within: Decimal) -> bool` — the same line-range walk as `remove`, selecting the table whose `notional` satisfies `at_least <= notional < at_least + within`, and add a test beside `remove`'s: an order written as `notional = "9000"` is removed by a placement of 108 shares at 82.85 (8,947.80) with `within=Decimal("82.85")`, and not by one of 100 shares. Print `settled  VSGX  FILLED  order 7  (removed from orders.toml)`; `sync` gains `--orders orders.toml`.

- [ ] **Step 4: CLI test** — a `sync` invocation with a FakeBroker carrying one FILLED `OrderRecord` for a placement recorded yesterday: asserts the ledger row is settled and the `[[order]]` is gone from a temp `orders.toml`.

- [ ] **Step 5: Run, sweep, commit** — `git commit -am "feat(sync): settle placements against the broker and clear them from orders.toml"`. Update `orders.example.toml`'s header comment: the "clear it every time" instruction becomes "`investbot sync` removes filled orders; anything still here after a sync is still owed".

### Task 3.5: Ledger staleness guard

**Files:**
- Modify: `src/investbot/ledger.py` — `positions_as_of()`, `latest_activity()`, `assert_fresh()`; `src/investbot/errors.py` — `StaleLedgerError`
- Modify: `src/investbot/cli/tax.py` (`harvest`, `gains`), `src/investbot/cli/plan.py` (`plan`) — call it; `--stale-ok` flag
- Test: `tests/test_ledger_staleness.py`, CLI tests

**Interfaces:**

```python
class StaleLedgerError(InvestbotError):
    def __init__(self, as_of: date, latest: date)     # message names both and the fix
Ledger.positions_as_of() -> date | None      # max(holdings.as_of)
Ledger.latest_activity() -> date | None      # max(transactions.trade_date, placements.placed_at::date)
Ledger.assert_fresh() -> None                # raises StaleLedgerError if as_of < latest
```

- [ ] **Step 1: Failing tests**

```python
def test_fresh_when_the_export_is_newer_than_every_fill(tmp_path): ...
def test_stale_when_a_fill_postdates_the_export(tmp_path):
    with pytest.raises(StaleLedgerError, match="import-positions"): ...
def test_no_export_at_all_is_stale_if_there_is_any_activity(tmp_path): ...
def test_an_empty_ledger_is_fresh(tmp_path): ...
```

- [ ] **Step 2: Implement** — two `SELECT MAX(...)` queries; `assert_fresh` compares; the error message: `"Positions export is dated {as_of} but the ledger knows of activity on {latest}. Every harvest and gains figure would be computed on stale share counts. Re-export positions from Schwab and run `investbot import-positions`, or pass --stale-ok to see the numbers with a warning."`

- [ ] **Step 3: Wire in** — `harvest`, `gains`, `plan` each: `try: ledger.assert_fresh() except StaleLedgerError as exc: if not stale_ok: typer.echo(str(exc)); raise typer.Exit(1); typer.echo(f"WARNING: {exc}")`. CLI tests: a stale ledger exits 1 with the message; `--stale-ok` proceeds and prints WARNING.

- [ ] **Step 4: Commit** — `git commit -am "feat(ledger): refuse tax figures on a positions export older than known fills"`.

### Task 3.6: Audit reader and reconciliation

**Files:**
- Modify: `src/investbot/audit.py` — `RunSummary`, `summarise(records) -> list[RunSummary]`, `dangling_placings(records) -> list[dict]`
- Create: `investbot audit` command in `src/investbot/cli/trade.py`
- Test: `tests/test_audit_reader.py`, `tests/test_cli_execute.py`

**Interfaces:**

```python
@dataclass(frozen=True)
class RunSummary:
    run_id: str; started: dt.datetime; armed: bool; placed: int; refused: int
    aborted: bool; abort_reason: str | None; dangling: int   # placing with no placed
def summarise(records: list[dict]) -> list[RunSummary]         # newest first
def dangling_placings(records: list[dict]) -> list[dict]       # the `placing` records with no `placed` for the same run+symbol+side
```

- [ ] **Step 1: Failing tests** — build record lists by hand (`run_start`, `placing`, `placed`, `run_end`; a second run with `placing` then `aborted`), assert the summaries and that the aborted run's `placing` is dangling.

- [ ] **Step 2: Implement** — group by `run_id`; `placed` counts `event == "placed"`; dangling = `placing` records whose `(run_id, symbol, side)` has no `placed`.

- [ ] **Step 3: The command** — `investbot audit [--reconcile] [--since DAYS=7]`. Default: a table of `RunSummary`. `--reconcile`: for each dangling `placing`, look for a broker `OrderRecord` since the run date with the same symbol/side/shares and print `AMBIGUOUS RESOLVED: run {id} {symbol} exists at broker as order {oid} ({status})` or `AMBIGUOUS UNRESOLVED: run {id} {symbol} -- no matching order at broker; check manually`. Then the reverse: broker orders since `--since` with no `placed` audit record → `UNAUDITED: order {oid} {symbol} {side} {qty} placed outside investbot`. Exit 1 if anything is unresolved or unaudited.

- [ ] **Step 4: Commit** — `git commit -am "feat(audit): investbot audit lists runs and reconciles ambiguous outcomes against the broker"`.

### Task 3.7: Multi-account execution

**Files:**
- Modify: `src/investbot/orderfile.py` — optional `account` key (last-4); `src/investbot/cli/trade.py` — `place --account`, `_execution_inputs(..., account_last4)`, one `execute_orders` call per account
- Test: `tests/test_orderfile.py`, `tests/test_cli_place.py`

- [ ] **Step 1: Failing tests** — `parse_orders` accepts `account = "4321"` and refuses a non-4-digit value; `place` with two orders for two accounts calls `execute_orders` twice with the right `account`/`account_ref` and reports under two headers; `place --account 4321` applies to orders without their own; an order naming an account the broker does not have is refused before the pipeline.

- [ ] **Step 2: Implement** — `OrderRequest.account: str | None`; `_KEYS` gains `"account"`; validate `re.fullmatch(r"\d{4}", value)`. In `place`: `by_account = defaultdict(list)`; default account is `--account` or the largest; for each account group, resolve `Account` and `AccountRef` by last-4 from `broker.accounts()` / `broker.account_refs()`, size, run `execute_orders`, print `LIVE - account ****{last4} - orders.toml`. `max_orders` is per run, so cap across accounts by decrementing what remains. Record placements with the right account.

- [ ] **Step 3: Update docs** — `orders.example.toml` shows `account = "1234"`; README "One account" bullet under *What it will not do* is deleted; ROADMAP item 7 moves to done.

- [ ] **Step 4: Commit** — `git commit -am "feat(place): route orders to named accounts"`.

---

## Phase 4 — `investbot doctor`

### Task 4.1: The checks

**Files:**
- Create: `src/investbot/doctor.py`
- Test: `tests/test_doctor.py`

**Interfaces:**

```python
@dataclass(frozen=True)
class Finding:
    level: str        # "ok" | "warn" | "fail"
    check: str
    message: str

def run_checks(*, policy, limits, ledger: Ledger | None, broker: Broker | None,
               orders_path: Path, today: date) -> list[Finding]
```

Each check is a function `check_<name>(...) -> Finding` so a test targets one. The set:

| check | fail when |
|---|---|
| `allowlist_in_policy` | a symbol in `limits.allowed_symbols` is not in `policy.symbols()` |
| `no_hold_only_on_allowlist` | intersection non-empty |
| `position_cap_clears_largest_class` | `limits.max_position_pct < max class target` |
| `order_cap_not_example_default` | warn: `max_order_value == 5000` and allowlist non-empty |
| `code_goals_name_their_enforcement` | a goal with `enforced_by == "code"` and empty `enforced_in` (the loader already refuses this; the check exists for a hand-edited file) |
| `expired_quarantines` | a `risk.toml` comment line matching `until (\d{4}-\d{2}-\d{2})` with a date `< today` — warn, naming the line |
| `token_life` | `broker.token_status()` under 24h → warn; expired → fail |
| `positions_export_age` | `ledger.assert_fresh()` raises → fail |
| `armed_with_pending_orders` | `limits.execution_enabled` and `orders_path` parses to ≥1 order → warn |
| `unsettled_placements` | any → warn, listing them, "run investbot sync" |

- [ ] **Step 1: Failing tests** — one per check, each constructing the minimal inputs to trip it and one to pass it. Use `FakeBroker` for `token_life`. `run_checks` with everything healthy returns only `ok` findings.

- [ ] **Step 2: Implement** — `risk.toml` comments for `expired_quarantines` are read from `Path("risk.toml").read_text()` passed in as `risk_text: str` (the loader discards comments).

- [ ] **Step 3: Commit** — `git commit -am "feat(doctor): the checks"`.

### Task 4.2: The command

**Files:**
- Create: `investbot doctor` in `src/investbot/cli/auth.py` (it is a setup command)
- Test: `tests/test_cli_init.py`

- [ ] **Step 1: Failing test** — a healthy install exits 0 and prints `ok` lines; an install whose `risk.toml` allowlists a symbol the policy does not map exits 1 with the check name and the symbol.

- [ ] **Step 2: Implement** — load policy/limits/ledger; broker via `_cli._broker()` inside `try` so an unauthorised checkout still runs the offline checks (report `token_life` as `warn: not authorised`); print `{level:<5} {check:<36} {message}`; exit 1 if any `fail`, 0 otherwise. `--strict` makes `warn` exit 1 too, for cron.

- [ ] **Step 3: Docs** — README quickstart step 5 becomes `investbot doctor`; `init`'s "Next" block adds it; ROADMAP items 3 moves to done; `tests/test_risk.py`'s `local_only` guards stay (they are the same checks, for the maintainer's own config, run by CI).

- [ ] **Step 4: Commit** — `git commit -am "feat: investbot doctor -- validate the private config pair; exit non-zero for cron"`.

---

## Self-review against the spec

- **Spec coverage.** Interface (2.1); contract on place_order (2.7, 2.15, 2.14 loop test); package layout (2.3, 2.4, 2.7, 2.8, 2.9, 2.11); selection via REGISTRY (2.8); every caller change in the spec's table (2.5 market, 2.6 reconcile, 2.7 orders, 2.8 cli, 2.10 execute, 2.11 sync, 2.12 mcp); every boundary test in the spec's table (2.14); FakeBroker as second implementation (2.9, 2.10 harness); CSV importers stay Schwab-shaped (2.11); docs (2.16). Nothing in the spec lacks a task.
- **Placeholders.** None: every step with code shows it. Where a step says "port each test", the target shape is given.
- **Type consistency.** `TradableQuote`, `MarketHours`, `OrderRecord`, `Trade`, `PlaceableOrder`, `Placement` are used with the field names from 2.1 throughout; `execute_orders`' new keyword set from 2.10 is what 2.10's harness, 3.2 and 3.7 call; `PlacementRow` from 3.1 is what 3.2, 3.4 and 3.5 use; `Broker.orders(account, *, since)` from 2.1 is what 2.10, 3.4 and 3.6 call.
- **Known judgment calls, decided here so the executor does not re-decide them:** `TokenStatus` moves to `protocol.py` (2.8) so the Protocol never imports a connector; `models.py` keeps Schwab's pydantic aliases as the one permitted wire-format exception (2.13); placements are recorded by `place` after the pipeline returns, not inside `execute_orders`, so `execute.py` stays free of the ledger — the audit log is the write-ahead record and 3.6 reconciles the gap.
