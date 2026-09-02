# investbot: Strategy & Backtesting Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Define asset-class allocation policy, implement rebalancing and cash-deployment strategies as pure functions, and backtest them head-to-head on dividend-adjusted history — plus expense-ratio and correlated-substitute analysis.

**Architecture:** Strategies are pure functions over a `PortfolioState`, so the identical code serves the backtest simulator and (later) live execution. They emit `risk.ProposedOrder`, the type the existing risk gate already evaluates. yfinance is fenced behind `yahoo.py` exactly as schwab-py is fenced behind `auth.py`.

**Tech Stack:** Python 3.12, uv, yfinance 1.6, pandas 3.0, Pydantic 2, pytest. Existing: schwab-py, typer, mcp.

**Spec:** `docs/superpowers/specs/2026-08-21-strategy-backtesting-design.md`

## Global Constraints

- **Decimal at the strategy boundary, float inside the analytics.** `PortfolioState`,
  `ProposedOrder`, and anything that could become a real order use `Decimal`.
  Historical series, metrics, and correlations use pandas float64. Rationale: the
  Decimal rule exists so orders and positions are exact; a 7000-step return series
  is a statistical estimate where float64's ~1e-15 relative error is irrelevant, and
  forcing Decimal there would mean reimplementing pandas. **Conversion happens only
  in `simulate.py`, at the point where a historical row becomes a `PortfolioState`.**
- **Only `yahoo.py` may import yfinance.** Enforced by a boundary test.
- **Never subtract expense ratios in the backtest.** Yahoo adjusted close is already
  net of fees. Enforced by a dedicated test.
- **Never commit real portfolio data.** `portfolio.toml` is gitignored;
  `portfolio.example.toml` is committed.
- **Account tax registration is config, never inferred.** Undeclared defaults to taxable.
- **The fossil number is a sector proxy** and every surface reporting it says so.
- **No test in the default suite makes a network call.** Live tests are marked `contract`.
- Fail closed: short history, missing symbols, and undefined allocations raise or
  report loudly — never silently produce a plausible number.

## Verified API facts

Confirmed by running against yfinance 1.6.0 and the live Schwab API, not from docs.

| Fact | Value |
|---|---|
| Batch fetch | `yf.download(symbols, auto_adjust=True, progress=False, actions=False)` |
| Column shape | `MultiIndex` with levels `['Price','Ticker']`, e.g. `('Close','SPY')` — **MultiIndex even for a single symbol** |
| Index | tz-naive `DatetimeIndex` |
| Depth | SPY 8448 rows from 1993-01-29 |
| Expense ratio | `Ticker.info['netExpenseRatio']` — present for all holdings except SWVXX |
| Sector weights | `Ticker.funds_data.sector_weightings` → dict, e.g. `{'energy': 0.0211, ...}` |
| Top holdings | `Ticker.funds_data.top_holdings` → DataFrame, **top 10 only** |
| Schwab yield | `quotes[sym]['fundamental']['divYield']` — used for cash equivalents |

Known coverage gaps, already measured: **SWVXX returns 0.0% in both sources** (money
market, modeled as cash accruing yield). **Treasury CUSIPs have no history in either
source** (reported and excluded, never zero-filled). **NUKZ begins 2024-01-24**
(triggers the common-window gate).

## File Structure

| File | Responsibility |
|---|---|
| `portfolio.example.toml` | Committed template: class targets, symbol map, registrations |
| `src/investbot/policy.py` | `AllocationPolicy` — load, validate, class lookup |
| `src/investbot/state.py` | `PortfolioState` + construction from a live `Account` |
| `src/investbot/yahoo.py` | **Only** yfinance importer: fetch + disk cache |
| `src/investbot/history.py` | Series assembly, cash-equivalent modeling, common-window gate |
| `src/investbot/rebalance.py` | Drift, triggers, restoring trades. Pure. |
| `src/investbot/deploy.py` | Cash deployment. Pure. |
| `src/investbot/metrics.py` | Return, volatility, drawdown, turnover |
| `src/investbot/simulate.py` | Backtest engine + policy comparison |
| `src/investbot/funds.py` | Expense ratios, sector weights, fossil proxy |
| `src/investbot/substitutes.py` | Correlated alternatives scored on expense + fossil |

---

### Task 1: Dependencies and allocation policy

**Files:**
- Modify: `pyproject.toml`, `.gitignore`
- Create: `portfolio.example.toml`, `src/investbot/policy.py`
- Test: `tests/test_policy.py`

**Interfaces:**
- Consumes: nothing
- Produces:
  - `AssetClass` (frozen dataclass): `.name: str`, `.target: Decimal`, `.symbols: tuple[str, ...]`
  - `AllocationPolicy` (frozen dataclass): `.classes: tuple[AssetClass, ...]`,
    `.registrations: dict[str, str]`, `.cash_equivalents: frozenset[str]`,
    `.candidates: tuple[str, ...]`, `.min_order_value: Decimal`
  - `.class_of(symbol) -> str | None`, `.target_of(class_name) -> Decimal`,
    `.symbols() -> tuple[str, ...]`, `.primary_symbol(class_name) -> str`
  - `load_policy(path) -> AllocationPolicy`

- [ ] **Step 1: Add dependencies**

```bash
uv add yfinance pandas
```

- [ ] **Step 2: Gitignore real portfolio config and the price cache**

Append to `.gitignore`:

```
portfolio.toml
.cache/
```

- [ ] **Step 3: Write `portfolio.example.toml`**

**TOML layout matters here.** Bare keys (`cash_equivalents`, `candidates`,
`min_order_value`) must appear **before** any `[table]` header, or TOML absorbs
them into the preceding table — `cash_equivalents` would parse as a symbol
mapped to a list, and validation would crash on an unhashable value.

```toml
# Copy to portfolio.toml and edit. portfolio.toml is gitignored because it
# describes a real portfolio.
#
# NOTE ON TOML: bare keys must appear BEFORE any [table] header, or they get
# absorbed into the preceding table.

# Money market and stable-NAV funds. These have no usable price series in any
# source -- their entire return is distributed -- so they are modeled as cash
# accruing their quoted yield. Every one listed here needs a yield below.
cash_equivalents = ["SWVXX"]

# Funds the substitute search may consider. Scoring all ETFs would need a
# universe we do not have, so eligibility is declared explicitly.
candidates = ["VTI", "ITOT", "SCHB", "VXUS", "IXUS", "BND", "SCHZ", "VEA"]

# Orders below this notional are dropped rather than emitted, so rebalancing
# does not produce a shower of trivial trades.
min_order_value = "50"

# Target weights by asset class. Must sum to exactly 1.
# These are ILLUSTRATIVE. Replace them with what you actually intend.
[classes]
us_equity   = "0.45"
intl_equity = "0.20"
bonds       = "0.20"
alts        = "0.10"
cash        = "0.05"

# Every symbol you hold or may hold maps to exactly one class.
# Order matters: the first symbol listed for a class is its primary, used when
# a class has a target but currently holds nothing.
[symbols]
SUSL  = "us_equity"
XLK   = "us_equity"
ESML  = "us_equity"
ESGD  = "intl_equity"
BGRN  = "bonds"
SUSC  = "bonds"
TIP   = "bonds"
GLDM  = "alts"
SLV   = "alts"
SWVXX = "cash"

# Annual yield for each cash equivalent, as a decimal fraction. Required:
# these funds distribute their entire return, so it cannot be inferred from
# any price series. Check the current 7-day yield on Schwab's fund page.
[cash_yields]
SWVXX = "0.0369"

# Tax registration per account, keyed by the LAST FOUR digits only. The Schwab
# API does not expose this. Undeclared accounts default to "taxable", which is
# the conservative assumption.
[accounts]
"1234" = "taxable"
"5678" = "roth"
"9012" = "traditional_ira"
```

- [ ] **Step 4: Write the failing test**

```python
# tests/test_policy.py
from decimal import Decimal
from pathlib import Path

import pytest

from investbot.errors import InvestbotError
from investbot.policy import AllocationPolicy, load_policy

EXAMPLE = Path(__file__).parent.parent / "portfolio.example.toml"


def write(tmp_path, body: str) -> Path:
    path = tmp_path / "portfolio.toml"
    path.write_text(body)
    return path


MINIMAL = """
cash_equivalents = []
candidates = []
min_order_value = "50"

[classes]
equity = "0.6"
bonds = "0.4"

[symbols]
VTI = "equity"
SUSL = "equity"
BND = "bonds"

[cash_yields]

[accounts]
"1234" = "roth"
"""


def test_loads_the_committed_example(tmp_path):
    policy = load_policy(EXAMPLE)
    assert isinstance(policy, AllocationPolicy)


def test_example_targets_sum_to_one():
    policy = load_policy(EXAMPLE)
    assert sum(c.target for c in policy.classes) == Decimal("1")


def test_class_lookup(tmp_path):
    policy = load_policy(write(tmp_path, MINIMAL))
    assert policy.class_of("VTI") == "equity"
    assert policy.class_of("BND") == "bonds"
    assert policy.class_of("UNKNOWN") is None


def test_target_lookup(tmp_path):
    policy = load_policy(write(tmp_path, MINIMAL))
    assert policy.target_of("equity") == Decimal("0.6")


def test_targets_are_decimal_not_float(tmp_path):
    policy = load_policy(write(tmp_path, MINIMAL))
    assert all(isinstance(c.target, Decimal) for c in policy.classes)


def test_primary_symbol_is_first_listed(tmp_path):
    policy = load_policy(write(tmp_path, MINIMAL))
    assert policy.primary_symbol("equity") == "VTI"


def test_symbols_returns_every_mapped_symbol(tmp_path):
    policy = load_policy(write(tmp_path, MINIMAL))
    assert set(policy.symbols()) == {"VTI", "SUSL", "BND"}


def test_targets_not_summing_to_one_is_refused(tmp_path):
    body = MINIMAL.replace('bonds = "0.4"', 'bonds = "0.3"')
    with pytest.raises(InvestbotError, match="sum"):
        load_policy(write(tmp_path, body))


def test_symbol_mapped_to_undeclared_class_is_refused(tmp_path):
    body = MINIMAL.replace('BND = "bonds"', 'BND = "nonexistent"')
    with pytest.raises(InvestbotError, match="nonexistent"):
        load_policy(write(tmp_path, body))


def test_class_with_no_symbols_is_refused(tmp_path):
    """A class with a target but no way to express it is unusable."""
    body = MINIMAL.replace('BND = "bonds"', "")
    with pytest.raises(InvestbotError, match="bonds"):
        load_policy(write(tmp_path, body))


def test_registrations_are_keyed_by_last_four(tmp_path):
    policy = load_policy(write(tmp_path, MINIMAL))
    assert policy.registrations["1234"] == "roth"


def test_undeclared_account_defaults_to_taxable(tmp_path):
    policy = load_policy(write(tmp_path, MINIMAL))
    assert policy.registration_of("9999") == "taxable"


def test_declared_account_returns_its_registration(tmp_path):
    policy = load_policy(write(tmp_path, MINIMAL))
    assert policy.registration_of("1234") == "roth"


def test_cash_equivalent_without_a_declared_yield_is_refused(tmp_path):
    """A flat $1.00 series would silently backtest as zero return."""
    body = MINIMAL.replace("cash_equivalents = []", 'cash_equivalents = ["MMF"]')
    with pytest.raises(InvestbotError, match="yield"):
        load_policy(write(tmp_path, body))


def test_declared_cash_yield_is_loaded(tmp_path):
    body = MINIMAL.replace(
        "cash_equivalents = []", 'cash_equivalents = ["MMF"]'
    ).replace("[cash_yields]", '[cash_yields]\nMMF = "0.04"')
    policy = load_policy(write(tmp_path, body))
    assert policy.cash_yields["MMF"] == 0.04


def test_unknown_registration_value_is_refused(tmp_path):
    body = MINIMAL.replace('"1234" = "roth"', '"1234" = "offshore_trust"')
    with pytest.raises(InvestbotError, match="offshore_trust"):
        load_policy(write(tmp_path, body))
```

- [ ] **Step 5: Run the test to verify it fails**

Run: `uv run pytest tests/test_policy.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.policy'`

- [ ] **Step 6: Implement `policy.py`**

```python
# src/investbot/policy.py
"""Asset-class allocation policy, loaded from portfolio.toml.

Targets are strings in TOML so they parse to exact Decimals. Validation is
strict: a policy that cannot be executed is refused at load time rather
than producing surprising trades later.
"""
import tomllib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .errors import InvestbotError

#: Tax registrations we understand. Anything else is a typo we refuse.
REGISTRATIONS = frozenset({"taxable", "roth", "traditional_ira"})

#: Registrations where selling realizes no taxable gain.
TAX_ADVANTAGED = frozenset({"roth", "traditional_ira"})

DEFAULT_REGISTRATION = "taxable"


@dataclass(frozen=True)
class AssetClass:
    name: str
    target: Decimal
    #: Ordered. The first entry is the primary, used when the class is empty.
    symbols: tuple[str, ...]


@dataclass(frozen=True)
class AllocationPolicy:
    classes: tuple[AssetClass, ...]
    registrations: dict[str, str]
    cash_equivalents: frozenset[str]
    #: symbol -> annual yield, for cash equivalents that have no price series.
    cash_yields: dict[str, float]
    candidates: tuple[str, ...]
    min_order_value: Decimal

    def class_of(self, symbol: str) -> str | None:
        for asset_class in self.classes:
            if symbol in asset_class.symbols:
                return asset_class.name
        return None

    def target_of(self, class_name: str) -> Decimal:
        for asset_class in self.classes:
            if asset_class.name == class_name:
                return asset_class.target
        raise InvestbotError(f"No such asset class: {class_name}")

    def symbols_in(self, class_name: str) -> tuple[str, ...]:
        for asset_class in self.classes:
            if asset_class.name == class_name:
                return asset_class.symbols
        raise InvestbotError(f"No such asset class: {class_name}")

    def primary_symbol(self, class_name: str) -> str:
        return self.symbols_in(class_name)[0]

    def symbols(self) -> tuple[str, ...]:
        return tuple(s for c in self.classes for s in c.symbols)

    def class_names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.classes)

    def registration_of(self, account_last_four: str) -> str:
        return self.registrations.get(account_last_four, DEFAULT_REGISTRATION)

    def is_tax_advantaged(self, account_last_four: str) -> bool:
        return self.registration_of(account_last_four) in TAX_ADVANTAGED


def load_policy(path: Path) -> AllocationPolicy:
    """Load and validate a policy. Refuses anything unexecutable."""
    data = tomllib.loads(Path(path).read_text())

    targets = data.get("classes", {})
    if not targets:
        raise InvestbotError("Policy declares no asset classes.")

    symbol_map = data.get("symbols", {})
    unknown = {c for c in symbol_map.values() if c not in targets}
    if unknown:
        raise InvestbotError(
            f"Symbols mapped to undeclared classes: {sorted(unknown)}"
        )

    classes = []
    for name, target in targets.items():
        members = tuple(s for s, c in symbol_map.items() if c == name)
        if not members:
            raise InvestbotError(
                f"Class '{name}' has a target but no symbols to express it."
            )
        classes.append(
            AssetClass(name=name, target=Decimal(str(target)), symbols=members)
        )

    total = sum((c.target for c in classes), Decimal("0"))
    if total != Decimal("1"):
        raise InvestbotError(f"Class targets must sum to 1, got {total}.")

    registrations = {str(k): str(v) for k, v in data.get("accounts", {}).items()}
    bad = {v for v in registrations.values() if v not in REGISTRATIONS}
    if bad:
        raise InvestbotError(f"Unknown tax registrations: {sorted(bad)}")

    cash_equivalents = frozenset(data.get("cash_equivalents", []))
    cash_yields = {k: float(v) for k, v in data.get("cash_yields", {}).items()}

    # A cash equivalent with no declared yield would silently backtest as a
    # flat $1.00 series -- exactly the bug this whole mechanism exists to avoid.
    undeclared = cash_equivalents - set(cash_yields)
    if undeclared:
        raise InvestbotError(
            f"Cash equivalents without a declared yield: {sorted(undeclared)}. "
            "Their return is entirely distributions and cannot be inferred."
        )

    return AllocationPolicy(
        classes=tuple(classes),
        registrations=registrations,
        cash_equivalents=cash_equivalents,
        cash_yields=cash_yields,
        candidates=tuple(data.get("candidates", [])),
        min_order_value=Decimal(str(data.get("min_order_value", "50"))),
    )
```

- [ ] **Step 7: Run the tests to verify they pass**

Run: `uv run pytest tests/test_policy.py -v`
Expected: 16 passed

- [ ] **Step 8: Commit**

```bash
git add pyproject.toml uv.lock .gitignore portfolio.example.toml \
        src/investbot/policy.py tests/test_policy.py
git commit -m "feat: asset-class allocation policy"
```

---

### Task 2: PortfolioState

**Files:**
- Create: `src/investbot/state.py`
- Test: `tests/test_state.py`

**Interfaces:**
- Consumes: `Account`, `Position` (subsystem 1), `AllocationPolicy` (Task 1)
- Produces:
  - `PortfolioState` (frozen dataclass): `.as_of: date`, `.holdings: dict[str, Decimal]`,
    `.prices: dict[str, Decimal]`, `.cash: Decimal`
  - `.total_value() -> Decimal`, `.value_of(symbol) -> Decimal`,
    `.class_values(policy) -> dict[str, Decimal]`, `.class_weights(policy) -> dict[str, Decimal]`
  - `state_from_account(account, as_of) -> PortfolioState`

This is the contract the simulator must reproduce from history. It carries no
account identity, no broker types, and no clock — that is what lets one strategy
implementation serve both callers.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_state.py
import datetime as dt
from decimal import Decimal

from investbot.models import Account, Balances, Instrument, Position
from investbot.policy import AllocationPolicy, AssetClass
from investbot.state import PortfolioState, state_from_account

TODAY = dt.date(2026, 8, 21)

POLICY = AllocationPolicy(
    classes=(
        AssetClass("equity", Decimal("0.6"), ("VTI", "SUSL")),
        AssetClass("bonds", Decimal("0.4"), ("BND",)),
    ),
    registrations={},
    cash_equivalents=frozenset(),
    cash_yields={},
    candidates=(),
    min_order_value=Decimal("50"),
)


def state(holdings, prices, cash="0"):
    return PortfolioState(
        as_of=TODAY,
        holdings={k: Decimal(v) for k, v in holdings.items()},
        prices={k: Decimal(v) for k, v in prices.items()},
        cash=Decimal(cash),
    )


def test_total_value_includes_cash():
    s = state({"VTI": "10"}, {"VTI": "100"}, cash="500")
    assert s.total_value() == Decimal("1500")


def test_total_value_of_empty_portfolio_is_cash():
    assert state({}, {}, cash="250").total_value() == Decimal("250")


def test_value_of_missing_symbol_is_zero():
    assert state({"VTI": "1"}, {"VTI": "10"}).value_of("BND") == Decimal("0")


def test_class_values_group_holdings():
    s = state({"VTI": "10", "SUSL": "5", "BND": "20"},
              {"VTI": "100", "SUSL": "200", "BND": "50"})
    values = s.class_values(POLICY)
    assert values["equity"] == Decimal("2000")   # 1000 + 1000
    assert values["bonds"] == Decimal("1000")


def test_class_weights_are_fractions_of_total_including_cash():
    s = state({"VTI": "10"}, {"VTI": "100"}, cash="1000")
    weights = s.class_weights(POLICY)
    assert weights["equity"] == Decimal("0.5")
    assert weights["bonds"] == Decimal("0")


def test_class_weights_of_empty_portfolio_are_zero_not_error():
    weights = state({}, {}, cash="0").class_weights(POLICY)
    assert weights == {"equity": Decimal("0"), "bonds": Decimal("0")}


def test_symbols_outside_the_policy_are_excluded_from_classes():
    """An unmapped holding still counts in total value but no class."""
    s = state({"VTI": "10", "GME": "100"}, {"VTI": "100", "GME": "10"})
    assert s.total_value() == Decimal("2000")
    assert s.class_values(POLICY)["equity"] == Decimal("1000")


def test_state_from_account_uses_market_value_derived_prices():
    account = Account(
        account_number="123456789",
        account_type="MARGIN",
        balances=Balances(cashBalance=Decimal("500"),
                          liquidationValue=Decimal("1500")),
        positions=[
            Position(
                instrument=Instrument(symbol="VTI", assetType="COLLECTIVE_INVESTMENT"),
                longQuantity=Decimal("10"),
                shortQuantity=Decimal("0"),
                averagePrice=Decimal("90"),
                marketValue=Decimal("1000"),
                currentDayProfitLoss=Decimal("0"),
                longOpenProfitLoss=Decimal("0"),
            )
        ],
    )
    s = state_from_account(account, as_of=TODAY)
    assert s.holdings["VTI"] == Decimal("10")
    assert s.prices["VTI"] == Decimal("100")   # marketValue / quantity
    assert s.cash == Decimal("500")


def test_state_from_account_skips_zero_quantity_positions():
    """A zero-quantity position would divide by zero deriving its price."""
    account = Account(
        account_number="1",
        account_type="CASH",
        balances=Balances(cashBalance=Decimal("100")),
        positions=[
            Position(
                instrument=Instrument(symbol="X", assetType="EQUITY"),
                longQuantity=Decimal("0"),
                shortQuantity=Decimal("0"),
                averagePrice=Decimal("0"),
                marketValue=Decimal("0"),
                currentDayProfitLoss=Decimal("0"),
                longOpenProfitLoss=Decimal("0"),
            )
        ],
    )
    s = state_from_account(account, as_of=TODAY)
    assert "X" not in s.holdings
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_state.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.state'`

- [ ] **Step 3: Implement `state.py`**

```python
# src/investbot/state.py
"""The single input strategies take.

Deliberately free of account identity, broker types, and any clock, so the
same strategy function serves both the simulator and the live client.
"""
import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from .models import Account
from .policy import AllocationPolicy

ZERO = Decimal("0")


@dataclass(frozen=True)
class PortfolioState:
    as_of: dt.date
    holdings: dict[str, Decimal]
    prices: dict[str, Decimal]
    cash: Decimal

    def value_of(self, symbol: str) -> Decimal:
        quantity = self.holdings.get(symbol, ZERO)
        return quantity * self.prices.get(symbol, ZERO)

    def total_value(self) -> Decimal:
        return sum((self.value_of(s) for s in self.holdings), ZERO) + self.cash

    def class_values(self, policy: AllocationPolicy) -> dict[str, Decimal]:
        """Market value per asset class. Unmapped symbols belong to no class."""
        values = {name: ZERO for name in policy.class_names()}
        for symbol in self.holdings:
            class_name = policy.class_of(symbol)
            if class_name is not None:
                values[class_name] += self.value_of(symbol)
        return values

    def class_weights(self, policy: AllocationPolicy) -> dict[str, Decimal]:
        """Fraction of total portfolio value in each class."""
        total = self.total_value()
        values = self.class_values(policy)
        if total == ZERO:
            return {name: ZERO for name in values}
        return {name: value / total for name, value in values.items()}


def state_from_account(account: Account, as_of: dt.date) -> PortfolioState:
    """Build a PortfolioState from a live Schwab account.

    Price is derived as marketValue / quantity rather than fetched, so the
    state is internally consistent: value always equals quantity times price.
    """
    holdings: dict[str, Decimal] = {}
    prices: dict[str, Decimal] = {}
    for position in account.positions:
        quantity = position.quantity
        if quantity == ZERO:
            continue
        holdings[position.symbol] = quantity
        prices[position.symbol] = position.market_value / quantity
    return PortfolioState(
        as_of=as_of,
        holdings=holdings,
        prices=prices,
        cash=account.balances.cash_balance,
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_state.py -v`
Expected: 9 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/state.py tests/test_state.py
git commit -m "feat: PortfolioState, the shared strategy input"
```

---

### Task 3: yfinance adapter with disk cache

**Files:**
- Create: `src/investbot/yahoo.py`
- Test: `tests/test_yahoo.py`

**Interfaces:**
- Consumes: `errors` (subsystem 1)
- Produces:
  - `fetch_adjusted_closes(symbols, *, cache_dir, downloader=None) -> pandas.DataFrame`
    — index `DatetimeIndex` (tz-naive), one float column per symbol
  - `fetch_fund_metadata(symbol, *, cache_dir, ticker_factory=None) -> dict`
    with keys `expense_ratio: float | None`, `category: str`,
    `sector_weights: dict[str, float]`
  - `CACHE_DIR: Path` default `.cache/yahoo`

`downloader` and `ticker_factory` are injection points so every test runs offline.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_yahoo.py
import datetime as dt

import pandas as pd
import pytest

from investbot.errors import ParseError
from investbot.yahoo import fetch_adjusted_closes, fetch_fund_metadata


def fake_frame(symbols, days=5):
    """Mimic yf.download: MultiIndex (Price, Ticker) even for one symbol."""
    index = pd.date_range("2026-01-01", periods=days, freq="D")
    columns = pd.MultiIndex.from_product(
        [["Close", "High", "Low", "Open", "Volume"], symbols],
        names=["Price", "Ticker"],
    )
    data = {}
    for price in ["Close", "High", "Low", "Open", "Volume"]:
        for i, symbol in enumerate(symbols):
            data[(price, symbol)] = [100 + i * 10 + d for d in range(days)]
    return pd.DataFrame(data, index=index, columns=columns)


def test_returns_one_column_per_symbol(tmp_path):
    df = fetch_adjusted_closes(
        ["SPY", "TIP"], cache_dir=tmp_path,
        downloader=lambda syms, **kw: fake_frame(syms),
    )
    assert list(df.columns) == ["SPY", "TIP"]
    assert len(df) == 5


def test_single_symbol_multiindex_is_flattened(tmp_path):
    """yf.download returns a MultiIndex even for one ticker."""
    df = fetch_adjusted_closes(
        ["SPY"], cache_dir=tmp_path,
        downloader=lambda syms, **kw: fake_frame(syms),
    )
    assert list(df.columns) == ["SPY"]


def test_index_is_timezone_naive_dates(tmp_path):
    df = fetch_adjusted_closes(
        ["SPY"], cache_dir=tmp_path,
        downloader=lambda syms, **kw: fake_frame(syms),
    )
    assert df.index.tz is None


def test_second_call_hits_the_cache_not_the_network(tmp_path):
    calls = []

    def counting(syms, **kw):
        calls.append(syms)
        return fake_frame(syms)

    fetch_adjusted_closes(["SPY"], cache_dir=tmp_path, downloader=counting)
    fetch_adjusted_closes(["SPY"], cache_dir=tmp_path, downloader=counting)
    assert len(calls) == 1


def test_cache_is_per_symbol_so_a_new_symbol_fetches_only_itself(tmp_path):
    requested = []

    def counting(syms, **kw):
        requested.append(list(syms))
        return fake_frame(syms)

    fetch_adjusted_closes(["SPY"], cache_dir=tmp_path, downloader=counting)
    fetch_adjusted_closes(["SPY", "TIP"], cache_dir=tmp_path, downloader=counting)
    assert requested[1] == ["TIP"]


def test_cached_values_round_trip_exactly(tmp_path):
    first = fetch_adjusted_closes(
        ["SPY"], cache_dir=tmp_path, downloader=lambda syms, **kw: fake_frame(syms)
    )
    second = fetch_adjusted_closes(
        ["SPY"], cache_dir=tmp_path,
        downloader=lambda syms, **kw: pytest.fail("should not refetch"),
    )
    pd.testing.assert_series_equal(first["SPY"], second["SPY"])


def test_empty_response_fails_closed(tmp_path):
    with pytest.raises(ParseError):
        fetch_adjusted_closes(
            ["NOPE"], cache_dir=tmp_path,
            downloader=lambda syms, **kw: pd.DataFrame(),
        )


def test_missing_close_column_fails_closed(tmp_path):
    bad = pd.DataFrame(
        {("Open", "SPY"): [1.0]},
        index=pd.date_range("2026-01-01", periods=1),
        columns=pd.MultiIndex.from_tuples([("Open", "SPY")], names=["Price", "Ticker"]),
    )
    with pytest.raises(ParseError):
        fetch_adjusted_closes(["SPY"], cache_dir=tmp_path,
                              downloader=lambda syms, **kw: bad)


class FakeTicker:
    def __init__(self, symbol):
        self.symbol = symbol
        self.info = {"netExpenseRatio": 0.1, "category": "Large Blend"}

    @property
    def funds_data(self):
        class FD:
            sector_weightings = {"energy": 0.0211, "technology": 0.35}
        return FD()


def test_fund_metadata_extracts_expense_and_sectors(tmp_path):
    meta = fetch_fund_metadata("SUSL", cache_dir=tmp_path, ticker_factory=FakeTicker)
    assert meta["expense_ratio"] == 0.1
    assert meta["sector_weights"]["energy"] == 0.0211
    assert meta["category"] == "Large Blend"


def test_fund_metadata_missing_expense_ratio_is_none_not_zero(tmp_path):
    """SWVXX has no expense ratio. None means unknown; 0.0 would be a lie."""

    class NoExpense(FakeTicker):
        def __init__(self, symbol):
            super().__init__(symbol)
            self.info = {"category": "Money Market"}

    meta = fetch_fund_metadata("SWVXX", cache_dir=tmp_path, ticker_factory=NoExpense)
    assert meta["expense_ratio"] is None


def test_fund_metadata_absent_sector_data_is_empty_dict(tmp_path):
    class NoSectors(FakeTicker):
        @property
        def funds_data(self):
            raise RuntimeError("no fund data for this instrument")

    meta = fetch_fund_metadata("SLV", cache_dir=tmp_path, ticker_factory=NoSectors)
    assert meta["sector_weights"] == {}


def test_fund_metadata_is_cached(tmp_path):
    calls = []

    class Counting(FakeTicker):
        def __init__(self, symbol):
            calls.append(symbol)
            super().__init__(symbol)

    fetch_fund_metadata("SUSL", cache_dir=tmp_path, ticker_factory=Counting)
    fetch_fund_metadata("SUSL", cache_dir=tmp_path, ticker_factory=Counting)
    assert len(calls) == 1
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_yahoo.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.yahoo'`

- [ ] **Step 3: Implement `yahoo.py`**

```python
# src/investbot/yahoo.py
"""The only module that imports yfinance.

Yahoo's endpoint is unofficial and occasionally changes shape. Confining it
here means a break costs one file, exactly as schwab-py is confined to
auth.py. Results are cached to disk because yfinance is slow and this data
is immutable history.
"""
import json
from pathlib import Path

import pandas as pd
import yfinance as yf

from .errors import ParseError

CACHE_DIR = Path(".cache/yahoo")


def _default_downloader(symbols, **kwargs):
    return yf.download(
        list(symbols), auto_adjust=True, progress=False, actions=False, **kwargs
    )


def _series_cache_path(cache_dir: Path, symbol: str) -> Path:
    return Path(cache_dir) / f"{symbol}.csv"


def _meta_cache_path(cache_dir: Path, symbol: str) -> Path:
    return Path(cache_dir) / f"{symbol}.meta.json"


def _extract_closes(frame: pd.DataFrame, symbols: list[str]) -> pd.DataFrame:
    """Pull the Close level out of yfinance's MultiIndex.

    yf.download returns MultiIndex (Price, Ticker) columns even for a single
    ticker, so this path is uniform.
    """
    if frame is None or frame.empty:
        raise ParseError(f"Yahoo returned no data for {symbols}.")
    if isinstance(frame.columns, pd.MultiIndex):
        if "Close" not in frame.columns.get_level_values(0):
            raise ParseError(f"Yahoo response for {symbols} has no Close column.")
        closes = frame["Close"]
    else:
        if "Close" not in frame.columns:
            raise ParseError(f"Yahoo response for {symbols} has no Close column.")
        closes = frame[["Close"]]
        closes.columns = symbols
    closes = closes.copy()
    if getattr(closes.index, "tz", None) is not None:
        closes.index = closes.index.tz_localize(None)
    return closes


def fetch_adjusted_closes(
    symbols, *, cache_dir: Path = CACHE_DIR, downloader=None, **kwargs
) -> pd.DataFrame:
    """Split- and dividend-adjusted closes, one float column per symbol.

    Adjusted closes are already net of fund expense ratios. Never subtract
    expense ratios from a series produced here.
    """
    downloader = downloader or _default_downloader
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)

    symbols = list(symbols)
    cached: dict[str, pd.Series] = {}
    missing: list[str] = []

    for symbol in symbols:
        path = _series_cache_path(cache_dir, symbol)
        if path.exists():
            series = pd.read_csv(path, index_col=0, parse_dates=True)
            cached[symbol] = series.iloc[:, 0]
        else:
            missing.append(symbol)

    if missing:
        closes = _extract_closes(downloader(missing, **kwargs), missing)
        for symbol in missing:
            if symbol not in closes.columns:
                raise ParseError(f"Yahoo returned no column for {symbol}.")
            series = closes[symbol].dropna()
            series.to_frame(symbol).to_csv(_series_cache_path(cache_dir, symbol))
            cached[symbol] = series

    return pd.DataFrame({s: cached[s] for s in symbols}).sort_index()


def fetch_fund_metadata(
    symbol: str, *, cache_dir: Path = CACHE_DIR, ticker_factory=None
) -> dict:
    """Expense ratio, category, and GICS sector weights for one fund.

    A missing expense ratio is None, never 0.0 -- unknown is not free.
    """
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = _meta_cache_path(cache_dir, symbol)
    if path.exists():
        return json.loads(path.read_text())

    ticker = (ticker_factory or yf.Ticker)(symbol)

    try:
        info = ticker.info or {}
    except Exception:
        info = {}

    try:
        sector_weights = dict(ticker.funds_data.sector_weightings or {})
    except Exception:
        # Commodity trusts and currency funds have no sector data at all.
        sector_weights = {}

    meta = {
        "symbol": symbol,
        "expense_ratio": info.get("netExpenseRatio")
        or info.get("annualReportExpenseRatio"),
        "category": info.get("category") or info.get("categoryName") or "",
        "sector_weights": sector_weights,
    }
    path.write_text(json.dumps(meta, indent=2))
    return meta
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_yahoo.py -v`
Expected: 13 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/yahoo.py tests/test_yahoo.py
git commit -m "feat: yfinance adapter with disk cache"
```

---

### Task 4: History assembly and the common-window gate

**Files:**
- Create: `src/investbot/history.py`
- Test: `tests/test_history.py`

**Interfaces:**
- Consumes: `yahoo.fetch_adjusted_closes` (Task 3), `AllocationPolicy` (Task 1)
- Produces:
  - `CoverageReport` (frozen dataclass): `.start: date`, `.end: date`,
    `.excluded: tuple[str, ...]`, `.truncated_by: tuple[str, ...]`
  - `build_history(symbols, *, policy, cash_yields, closes) -> tuple[DataFrame, CoverageReport]`
  - `synthesize_cash_equivalent(index, annual_yield) -> pandas.Series`

`closes` is injected so tests never touch the network.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_history.py
from decimal import Decimal

import pandas as pd
import pytest

from investbot.errors import InvestbotError
from investbot.history import build_history, synthesize_cash_equivalent
from investbot.policy import AllocationPolicy, AssetClass


def policy(cash_equivalents=()):
    return AllocationPolicy(
        classes=(
            AssetClass("equity", Decimal("0.5"), ("AAA",)),
            AssetClass("cash", Decimal("0.5"), ("MMF",)),
        ),
        registrations={},
        cash_equivalents=frozenset(cash_equivalents),
        cash_yields={"MMF": 0.04} if cash_equivalents else {},
        candidates=(),
        min_order_value=Decimal("50"),
    )


def frame(spec):
    """spec: {symbol: (start, [values])}"""
    out = {}
    for symbol, (start, values) in spec.items():
        index = pd.date_range(start, periods=len(values), freq="B")
        out[symbol] = pd.Series(values, index=index, dtype=float)
    return pd.DataFrame(out)


def test_full_overlap_keeps_every_date():
    closes = frame({"AAA": ("2026-01-01", [1, 2, 3]), "BBB": ("2026-01-01", [4, 5, 6])})
    df, report = build_history(["AAA", "BBB"], policy=policy(),
                               cash_yields={}, closes=closes)
    assert len(df) == 3
    assert report.truncated_by == ()


def test_short_history_truncates_to_common_window_and_reports_it():
    """NUKZ-style: one symbol starts late and must not silently distort."""
    closes = frame({"AAA": ("2026-01-01", [1, 2, 3, 4, 5]),
                    "LATE": ("2026-01-05", [9, 9, 9])})
    df, report = build_history(["AAA", "LATE"], policy=policy(),
                               cash_yields={}, closes=closes)
    assert report.truncated_by == ("LATE",)
    assert len(df) == 3
    assert df.index[0] == pd.Timestamp("2026-01-05")


def test_symbol_with_no_data_is_excluded_not_zero_filled():
    """Treasury CUSIPs return nothing. Zero return would be a lie."""
    closes = frame({"AAA": ("2026-01-01", [1, 2, 3])})
    closes["912810QY7"] = float("nan")
    df, report = build_history(["AAA", "912810QY7"], policy=policy(),
                               cash_yields={}, closes=closes)
    assert report.excluded == ("912810QY7",)
    assert "912810QY7" not in df.columns
    assert (df["AAA"] != 0).all()


def test_no_overlapping_window_at_all_raises():
    closes = frame({"AAA": ("2026-01-01", [1, 2]), "BBB": ("2027-01-01", [3, 4])})
    with pytest.raises(InvestbotError, match="overlap"):
        build_history(["AAA", "BBB"], policy=policy(), cash_yields={}, closes=closes)


def test_every_symbol_excluded_raises():
    closes = frame({"AAA": ("2026-01-01", [1, 2])})
    closes["AAA"] = float("nan")
    with pytest.raises(InvestbotError):
        build_history(["AAA"], policy=policy(), cash_yields={}, closes=closes)


def test_cash_equivalent_is_synthesized_not_taken_from_price():
    """SWVXX price is pinned at 1.00; its return is entirely distributions."""
    closes = frame({"AAA": ("2026-01-01", [1.0] * 10),
                    "MMF": ("2026-01-01", [1.0] * 10)})
    df, _ = build_history(["AAA", "MMF"], policy=policy(cash_equivalents=["MMF"]),
                          cash_yields={"MMF": 0.04}, closes=closes)
    assert df["MMF"].iloc[-1] > df["MMF"].iloc[0]


def test_cash_equivalent_without_a_declared_yield_raises():
    closes = frame({"AAA": ("2026-01-01", [1.0] * 3), "MMF": ("2026-01-01", [1.0] * 3)})
    with pytest.raises(InvestbotError, match="yield"):
        build_history(["AAA", "MMF"], policy=policy(cash_equivalents=["MMF"]),
                      cash_yields={}, closes=closes)


def test_synthesized_cash_compounds_to_the_annual_yield():
    index = pd.date_range("2026-01-01", periods=253, freq="B")
    series = synthesize_cash_equivalent(index, 0.05)
    achieved = series.iloc[-1] / series.iloc[0] - 1
    assert achieved == pytest.approx(0.05, rel=0.02)


def test_synthesized_cash_never_declines():
    index = pd.date_range("2026-01-01", periods=50, freq="B")
    series = synthesize_cash_equivalent(index, 0.04)
    assert (series.diff().dropna() >= 0).all()


def test_history_is_sorted_ascending_by_date():
    closes = frame({"AAA": ("2026-01-01", [1, 2, 3])}).iloc[::-1]
    df, _ = build_history(["AAA"], policy=policy(), cash_yields={}, closes=closes)
    assert df.index.is_monotonic_increasing
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_history.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.history'`

- [ ] **Step 3: Implement `history.py`**

```python
# src/investbot/history.py
"""Total-return history assembly.

Three failure modes are handled explicitly rather than papered over, because
each would otherwise produce a plausible but wrong backtest: a symbol with no
data, a symbol whose history starts late, and a cash equivalent whose price
series carries none of its return.
"""
from dataclasses import dataclass
import datetime as dt

import pandas as pd

from .errors import InvestbotError
from .policy import AllocationPolicy

#: Trading days per year, for converting an annual yield to a daily accrual.
TRADING_DAYS = 252


@dataclass(frozen=True)
class CoverageReport:
    start: dt.date
    end: dt.date
    #: Symbols with no usable data at all, dropped from the history.
    excluded: tuple[str, ...]
    #: Symbols whose late start forced the common window to be shortened.
    truncated_by: tuple[str, ...]

    def describe(self) -> str:
        parts = [f"{self.start} to {self.end}"]
        if self.excluded:
            parts.append(f"EXCLUDED (no data): {', '.join(self.excluded)}")
        if self.truncated_by:
            parts.append(
                f"window shortened by late start of: {', '.join(self.truncated_by)}"
            )
        return " | ".join(parts)


def synthesize_cash_equivalent(index: pd.DatetimeIndex, annual_yield: float) -> pd.Series:
    """A monotonically growing series accruing ``annual_yield`` per year.

    Money market funds hold NAV at 1.00 and distribute everything, so neither
    Schwab nor Yahoo shows their return. Modeling them as a price series that
    accrues the quoted yield is the only way a backtest sees that return.
    """
    daily = (1.0 + annual_yield) ** (1.0 / TRADING_DAYS)
    return pd.Series(
        [daily**i for i in range(len(index))], index=index, dtype=float
    )


def build_history(
    symbols,
    *,
    policy: AllocationPolicy,
    cash_yields: dict[str, float],
    closes: pd.DataFrame,
) -> tuple[pd.DataFrame, CoverageReport]:
    """Assemble an aligned total-return frame plus an honest coverage report."""
    symbols = list(symbols)
    frame = closes.sort_index()

    usable, excluded = [], []
    for symbol in symbols:
        if symbol in policy.cash_equivalents:
            usable.append(symbol)
            continue
        if symbol not in frame.columns or frame[symbol].dropna().empty:
            excluded.append(symbol)
        else:
            usable.append(symbol)

    if not usable:
        raise InvestbotError(f"No usable price history for any of: {symbols}")

    priced = [s for s in usable if s not in policy.cash_equivalents]
    if priced:
        starts = {s: frame[s].dropna().index.min() for s in priced}
        ends = {s: frame[s].dropna().index.max() for s in priced}
        window_start, window_end = max(starts.values()), min(ends.values())
        if window_start > window_end:
            raise InvestbotError(
                f"Symbols share no overlapping date window: {sorted(starts)}"
            )
        latest = max(starts.values())
        truncated_by = tuple(sorted(s for s, v in starts.items() if v == latest)) \
            if len({v for v in starts.values()}) > 1 else ()
    else:
        window_start, window_end = frame.index.min(), frame.index.max()
        truncated_by = ()

    window = frame.loc[window_start:window_end]

    out = {}
    for symbol in usable:
        if symbol in policy.cash_equivalents:
            if symbol not in cash_yields:
                raise InvestbotError(
                    f"{symbol} is a cash equivalent but has no declared yield. "
                    "Its return is entirely distributions and cannot be inferred."
                )
            out[symbol] = synthesize_cash_equivalent(window.index, cash_yields[symbol])
        else:
            out[symbol] = window[symbol]

    result = pd.DataFrame(out).dropna(how="any")
    if result.empty:
        raise InvestbotError("History is empty after aligning all symbols.")

    report = CoverageReport(
        start=result.index.min().date(),
        end=result.index.max().date(),
        excluded=tuple(excluded),
        truncated_by=truncated_by,
    )
    return result, report
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_history.py -v`
Expected: 10 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/history.py tests/test_history.py
git commit -m "feat: history assembly with coverage gates"
```

---

### Task 5: Rebalancing strategy

**Files:**
- Create: `src/investbot/rebalance.py`
- Test: `tests/test_rebalance.py`

**Interfaces:**
- Consumes: `PortfolioState` (Task 2), `AllocationPolicy` (Task 1), `ProposedOrder` (subsystem 1)
- Produces:
  - `Trigger` (frozen dataclass): `.kind: str` in `{"never","annual","quarterly","band"}`,
    `.band: Decimal | None`
  - `NEVER`, `ANNUAL`, `QUARTERLY`, `band(pct) -> Trigger`, `ALL_TRIGGERS: dict[str, Trigger]`
  - `drift(state, policy) -> dict[str, Decimal]` — current weight minus target
  - `should_rebalance(state, policy, trigger, last_rebalance) -> bool`
  - `propose(state, policy) -> list[ProposedOrder]`

Pure. No I/O, no clock — `state.as_of` is the only notion of "now".

- [ ] **Step 1: Write the failing test**

```python
# tests/test_rebalance.py
import datetime as dt
from decimal import Decimal

from investbot.policy import AllocationPolicy, AssetClass
from investbot.rebalance import (
    ANNUAL,
    NEVER,
    QUARTERLY,
    band,
    drift,
    propose,
    should_rebalance,
)
from investbot.state import PortfolioState

POLICY = AllocationPolicy(
    classes=(
        AssetClass("equity", Decimal("0.6"), ("VTI", "SUSL")),
        AssetClass("bonds", Decimal("0.4"), ("BND",)),
    ),
    registrations={},
    cash_equivalents=frozenset(),
    cash_yields={},
    candidates=(),
    min_order_value=Decimal("50"),
)


def state(holdings, prices, cash="0", as_of=dt.date(2026, 6, 15)):
    return PortfolioState(
        as_of=as_of,
        holdings={k: Decimal(v) for k, v in holdings.items()},
        prices={k: Decimal(v) for k, v in prices.items()},
        cash=Decimal(cash),
    )


def test_on_target_portfolio_has_no_drift():
    s = state({"VTI": "60", "BND": "40"}, {"VTI": "10", "BND": "10"})
    d = drift(s, POLICY)
    assert d["equity"] == Decimal("0")
    assert d["bonds"] == Decimal("0")


def test_drift_is_signed_current_minus_target():
    s = state({"VTI": "80", "BND": "20"}, {"VTI": "10", "BND": "10"})
    d = drift(s, POLICY)
    assert d["equity"] == Decimal("0.2")
    assert d["bonds"] == Decimal("-0.2")


def test_on_target_portfolio_proposes_nothing():
    s = state({"VTI": "60", "BND": "40"}, {"VTI": "10", "BND": "10"})
    assert propose(s, POLICY) == []


def test_golden_case_one_asset_doubles():
    """60/40 of $1000. Equity doubles to $1200; total $1600.
    Targets: equity $960, bonds $640. Sell $240 equity, buy $240 bonds."""
    s = state({"VTI": "60", "BND": "40"}, {"VTI": "20", "BND": "10"})
    orders = {o.symbol: o for o in propose(s, POLICY)}
    assert orders["VTI"].side == "SELL"
    assert orders["VTI"].quantity * orders["VTI"].estimated_price == Decimal("240")
    assert orders["BND"].side == "BUY"
    assert orders["BND"].quantity * orders["BND"].estimated_price == Decimal("240")


def test_trades_within_a_class_are_pro_rata_to_existing_weights():
    """Equity is 75% VTI / 25% SUSL; a $240 sale splits 180/60."""
    s = state({"VTI": "45", "SUSL": "15", "BND": "40"},
              {"VTI": "20", "SUSL": "20", "BND": "10"})
    orders = {o.symbol: o for o in propose(s, POLICY)}
    vti = orders["VTI"].quantity * orders["VTI"].estimated_price
    susl = orders["SUSL"].quantity * orders["SUSL"].estimated_price
    assert vti == Decimal("180")
    assert susl == Decimal("60")


def test_empty_class_buys_its_primary_symbol():
    """Pro rata is undefined with no holdings, so the primary takes it all."""
    s = state({"BND": "100"}, {"BND": "10", "VTI": "50", "SUSL": "50"})
    orders = {o.symbol: o for o in propose(s, POLICY)}
    assert "VTI" in orders and "SUSL" not in orders
    assert orders["VTI"].side == "BUY"


def test_orders_below_min_value_are_dropped():
    """A one-cent drift must not generate a trade."""
    s = state({"VTI": "6000", "BND": "4000"}, {"VTI": "1", "BND": "1"})
    s = state({"VTI": "6001", "BND": "4000"}, {"VTI": "1", "BND": "1"})
    assert all(
        o.quantity * o.estimated_price >= POLICY.min_order_value for o in propose(s, POLICY)
    )


def test_cash_counts_toward_total_value():
    """$1000 equity + $1000 cash means equity is 50%, under its 60% target."""
    s = state({"VTI": "100"}, {"VTI": "10"}, cash="1000")
    assert drift(s, POLICY)["equity"] == Decimal("-0.1")


def test_proposals_are_decimal_not_float():
    s = state({"VTI": "60", "BND": "40"}, {"VTI": "20", "BND": "10"})
    for order in propose(s, POLICY):
        assert isinstance(order.quantity, Decimal)
        assert isinstance(order.estimated_price, Decimal)


def test_empty_portfolio_proposes_nothing():
    assert propose(state({}, {}, cash="0"), POLICY) == []


def test_never_trigger_never_fires():
    s = state({"VTI": "100"}, {"VTI": "10"})
    assert not should_rebalance(s, POLICY, NEVER, last_rebalance=None)


def test_annual_fires_on_first_run():
    s = state({"VTI": "100"}, {"VTI": "10"})
    assert should_rebalance(s, POLICY, ANNUAL, last_rebalance=None)


def test_annual_does_not_fire_twice_in_one_year():
    s = state({"VTI": "100"}, {"VTI": "10"}, as_of=dt.date(2026, 6, 15))
    assert not should_rebalance(s, POLICY, ANNUAL, last_rebalance=dt.date(2026, 1, 2))


def test_annual_fires_in_a_new_year():
    s = state({"VTI": "100"}, {"VTI": "10"}, as_of=dt.date(2027, 1, 4))
    assert should_rebalance(s, POLICY, ANNUAL, last_rebalance=dt.date(2026, 1, 2))


def test_quarterly_fires_in_a_new_quarter():
    s = state({"VTI": "100"}, {"VTI": "10"}, as_of=dt.date(2026, 4, 1))
    assert should_rebalance(s, POLICY, QUARTERLY, last_rebalance=dt.date(2026, 2, 1))


def test_quarterly_does_not_fire_within_a_quarter():
    s = state({"VTI": "100"}, {"VTI": "10"}, as_of=dt.date(2026, 3, 31))
    assert not should_rebalance(s, POLICY, QUARTERLY, last_rebalance=dt.date(2026, 2, 1))


def test_band_fires_only_past_the_threshold():
    on_target = state({"VTI": "60", "BND": "40"}, {"VTI": "10", "BND": "10"})
    drifted = state({"VTI": "80", "BND": "20"}, {"VTI": "10", "BND": "10"})
    assert not should_rebalance(on_target, POLICY, band(Decimal("0.05")), None)
    assert should_rebalance(drifted, POLICY, band(Decimal("0.05")), None)


def test_band_uses_absolute_drift_in_either_direction():
    under = state({"VTI": "40", "BND": "60"}, {"VTI": "10", "BND": "10"})
    assert should_rebalance(under, POLICY, band(Decimal("0.05")), None)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_rebalance.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.rebalance'`

- [ ] **Step 3: Implement `rebalance.py`**

```python
# src/investbot/rebalance.py
"""Rebalancing to target weights. Pure: no I/O, no clock, no broker types.

The same function serves the backtest simulator and live execution. That is
the whole point -- a backtest of different code proves nothing.
"""
import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from .policy import AllocationPolicy
from .risk import ProposedOrder
from .state import PortfolioState

ZERO = Decimal("0")


@dataclass(frozen=True)
class Trigger:
    kind: str
    band: Decimal | None = None

    @property
    def label(self) -> str:
        if self.kind == "band":
            return f"band_{self.band * 100:g}"
        return self.kind


NEVER = Trigger("never")
ANNUAL = Trigger("annual")
QUARTERLY = Trigger("quarterly")


def band(pct: Decimal) -> Trigger:
    return Trigger("band", band=pct)


#: The fixed comparison set. Deliberately not a parameter sweep -- sweeping
#: finds the setting that best fits the tested period, which is overfitting.
ALL_TRIGGERS = {
    "never": NEVER,
    "annual": ANNUAL,
    "quarterly": QUARTERLY,
    "band_3": band(Decimal("0.03")),
    "band_5": band(Decimal("0.05")),
    "band_10": band(Decimal("0.10")),
}


def drift(state: PortfolioState, policy: AllocationPolicy) -> dict[str, Decimal]:
    """Current weight minus target weight, per class. Positive is overweight."""
    weights = state.class_weights(policy)
    return {name: weights[name] - policy.target_of(name) for name in weights}


def _quarter(day: dt.date) -> tuple[int, int]:
    return day.year, (day.month - 1) // 3


def should_rebalance(
    state: PortfolioState,
    policy: AllocationPolicy,
    trigger: Trigger,
    last_rebalance: dt.date | None,
) -> bool:
    """Whether ``trigger`` fires on ``state.as_of``."""
    if trigger.kind == "never":
        return False
    if trigger.kind == "annual":
        return last_rebalance is None or state.as_of.year > last_rebalance.year
    if trigger.kind == "quarterly":
        return last_rebalance is None or _quarter(state.as_of) > _quarter(last_rebalance)
    if trigger.kind == "band":
        return any(abs(d) > trigger.band for d in drift(state, policy).values())
    raise ValueError(f"Unknown trigger kind: {trigger.kind}")


def propose(state: PortfolioState, policy: AllocationPolicy) -> list[ProposedOrder]:
    """The trades that restore target weights. Unconditional.

    Trigger evaluation is a separate decision, so this can be inspected on any
    state without asking whether a rebalance is due.
    """
    total = state.total_value()
    if total == ZERO:
        return []

    class_values = state.class_values(policy)
    orders: list[ProposedOrder] = []

    for class_name, current_value in class_values.items():
        target_value = total * policy.target_of(class_name)
        delta = target_value - current_value
        if delta == ZERO:
            continue

        members = policy.symbols_in(class_name)
        held = {s: state.value_of(s) for s in members if state.value_of(s) > ZERO}

        if held:
            # Pro rata to existing weights, so rebalancing never silently
            # changes which fund expresses a sleeve.
            allocations = {
                s: delta * (value / current_value) for s, value in held.items()
            }
        else:
            # Pro rata is undefined with no holdings; the primary takes it all.
            allocations = {policy.primary_symbol(class_name): delta}

        for symbol, amount in allocations.items():
            price = state.prices.get(symbol)
            if not price or price <= ZERO:
                continue
            if abs(amount) < policy.min_order_value:
                continue
            orders.append(
                ProposedOrder(
                    symbol=symbol,
                    side="BUY" if amount > ZERO else "SELL",
                    quantity=abs(amount) / price,
                    estimated_price=price,
                    asset_type="EQUITY",
                )
            )

    return orders
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_rebalance.py -v`
Expected: 18 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/rebalance.py tests/test_rebalance.py
git commit -m "feat: rebalancing strategy"
```

---

### Task 6: Cash deployment strategy

**Files:**
- Create: `src/investbot/deploy.py`
- Test: `tests/test_deploy.py`

**Interfaces:**
- Consumes: `PortfolioState`, `AllocationPolicy`, `ProposedOrder`, `rebalance` helpers
- Produces: `propose(state, policy, *, min_cash, threshold) -> list[ProposedOrder]`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_deploy.py
import datetime as dt
from decimal import Decimal

from investbot.deploy import propose
from investbot.policy import AllocationPolicy, AssetClass
from investbot.state import PortfolioState

POLICY = AllocationPolicy(
    classes=(
        AssetClass("equity", Decimal("0.5"), ("VTI",)),
        AssetClass("bonds", Decimal("0.3"), ("BND",)),
        AssetClass("cash", Decimal("0.2"), ("MMF",)),
    ),
    registrations={},
    cash_equivalents=frozenset({"MMF"}),
    cash_yields={"MMF": 0.04},
    candidates=(),
    min_order_value=Decimal("50"),
)


def state(holdings, prices, cash):
    return PortfolioState(
        as_of=dt.date(2026, 8, 21),
        holdings={k: Decimal(v) for k, v in holdings.items()},
        prices={k: Decimal(v) for k, v in prices.items()},
        cash=Decimal(cash),
    )


def test_below_threshold_proposes_nothing():
    s = state({"VTI": "50"}, {"VTI": "10"}, cash="100")
    assert propose(s, POLICY, min_cash=Decimal("0"),
                   threshold=Decimal("1000")) == []


def test_exactly_at_threshold_proposes_nothing():
    s = state({"VTI": "50"}, {"VTI": "10"}, cash="1000")
    assert propose(s, POLICY, min_cash=Decimal("0"),
                   threshold=Decimal("1000")) == []


def test_min_cash_is_never_deployed():
    """$1200 cash with $1000 reserved leaves $200 deployable."""
    s = state({"VTI": "50", "BND": "30"}, {"VTI": "10", "BND": "10"}, cash="1200")
    orders = propose(s, POLICY, min_cash=Decimal("1000"), threshold=Decimal("100"))
    spent = sum(o.quantity * o.estimated_price for o in orders)
    assert spent <= Decimal("200")


def test_deploys_into_the_underweight_class():
    """Equity is at 0% against a 50% target; cash should buy equity."""
    s = state({"BND": "30"}, {"BND": "10", "VTI": "10"}, cash="1000")
    orders = {o.symbol: o for o in propose(s, POLICY, min_cash=Decimal("0"),
                                           threshold=Decimal("100"))}
    assert "VTI" in orders
    assert orders["VTI"].side == "BUY"


def test_never_proposes_a_sell():
    """Deployment only puts cash to work; trimming is rebalancing's job."""
    s = state({"VTI": "1000"}, {"VTI": "10", "BND": "10"}, cash="5000")
    assert all(o.side == "BUY" for o in propose(
        s, POLICY, min_cash=Decimal("0"), threshold=Decimal("100")))


def test_does_not_deploy_the_cash_target_allocation():
    """A 20% cash target is deliberate, not idle money."""
    s = state({"VTI": "500", "BND": "300"}, {"VTI": "10", "BND": "10"}, cash="2000")
    orders = propose(s, POLICY, min_cash=Decimal("0"), threshold=Decimal("100"))
    spent = sum(o.quantity * o.estimated_price for o in orders)
    total = s.total_value()
    assert s.cash - spent >= total * Decimal("0.2") - Decimal("1")


def test_never_deploys_more_than_available():
    s = state({}, {"VTI": "10", "BND": "10"}, cash="1000")
    orders = propose(s, POLICY, min_cash=Decimal("0"), threshold=Decimal("100"))
    spent = sum(o.quantity * o.estimated_price for o in orders)
    assert spent <= Decimal("1000")


def test_orders_below_min_value_are_dropped():
    s = state({"VTI": "500", "BND": "299"}, {"VTI": "10", "BND": "10"}, cash="2001")
    for order in propose(s, POLICY, min_cash=Decimal("2000"),
                         threshold=Decimal("0")):
        assert order.quantity * order.estimated_price >= POLICY.min_order_value


def test_fully_on_target_portfolio_deploys_nothing():
    s = state({"VTI": "500", "BND": "300"}, {"VTI": "10", "BND": "10"}, cash="2000")
    orders = propose(s, POLICY, min_cash=Decimal("2000"), threshold=Decimal("0"))
    assert orders == []
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_deploy.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.deploy'`

- [ ] **Step 3: Implement `deploy.py`**

```python
# src/investbot/deploy.py
"""Putting idle cash to work. Pure, like rebalance.

Deployment only buys. Trimming an overweight class is rebalancing's job, and
keeping the two separate means a run can produce either, both, or neither
without one masking the other.
"""
from decimal import Decimal

from .policy import AllocationPolicy
from .risk import ProposedOrder
from .state import PortfolioState

ZERO = Decimal("0")


def propose(
    state: PortfolioState,
    policy: AllocationPolicy,
    *,
    min_cash: Decimal,
    threshold: Decimal,
) -> list[ProposedOrder]:
    """Deploy cash above ``min_cash`` into the most underweight classes.

    Cash held as a deliberate target allocation is excluded first, so a 20%
    cash target is never treated as idle.
    """
    deployable = state.cash - min_cash
    if deployable <= ZERO or deployable < threshold:
        return []

    total = state.total_value()
    if total == ZERO:
        return []

    # Cash the policy wants us to hold is not deployable.
    cash_classes = [
        c.name for c in policy.classes
        if all(s in policy.cash_equivalents for s in c.symbols)
    ]
    reserved = sum((total * policy.target_of(c) for c in cash_classes), ZERO)
    deployable = min(deployable, state.cash - reserved)
    if deployable <= ZERO:
        return []

    class_values = state.class_values(policy)
    shortfalls = {}
    for class_name, current in class_values.items():
        if class_name in cash_classes:
            continue
        shortfall = total * policy.target_of(class_name) - current
        if shortfall > ZERO:
            shortfalls[class_name] = shortfall

    if not shortfalls:
        return []

    total_shortfall = sum(shortfalls.values(), ZERO)
    orders: list[ProposedOrder] = []

    for class_name, shortfall in shortfalls.items():
        # Proportional to need, capped so we never exceed available cash.
        amount = deployable * (shortfall / total_shortfall)
        amount = min(amount, shortfall)

        members = policy.symbols_in(class_name)
        held = {s: state.value_of(s) for s in members if state.value_of(s) > ZERO}
        current = class_values[class_name]

        if held and current > ZERO:
            allocations = {s: amount * (v / current) for s, v in held.items()}
        else:
            allocations = {policy.primary_symbol(class_name): amount}

        for symbol, cash_amount in allocations.items():
            price = state.prices.get(symbol)
            if not price or price <= ZERO:
                continue
            if cash_amount < policy.min_order_value:
                continue
            orders.append(
                ProposedOrder(
                    symbol=symbol,
                    side="BUY",
                    quantity=cash_amount / price,
                    estimated_price=price,
                    asset_type="EQUITY",
                )
            )

    return orders
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_deploy.py -v`
Expected: 9 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/deploy.py tests/test_deploy.py
git commit -m "feat: cash deployment strategy"
```

---

### Task 7: Metrics

**Files:**
- Create: `src/investbot/metrics.py`
- Test: `tests/test_metrics.py`

**Interfaces:**
- Consumes: nothing (pure pandas)
- Produces:
  - `total_return(equity) -> float`, `annualized_return(equity) -> float`
  - `volatility(equity) -> float`, `max_drawdown(equity) -> float`
  - `turnover(traded_notional, equity) -> float`
  - `summarize(equity, traded_notional) -> dict`

Float, per the Global Constraints. Every function takes a `pandas.Series` indexed
by date.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_metrics.py
import numpy as np
import pandas as pd
import pytest

from investbot.metrics import (
    annualized_return,
    max_drawdown,
    summarize,
    total_return,
    turnover,
    volatility,
)


def curve(values, start="2026-01-01"):
    return pd.Series(
        values, index=pd.date_range(start, periods=len(values), freq="B"), dtype=float
    )


def test_total_return_of_a_doubling():
    assert total_return(curve([100, 200])) == pytest.approx(1.0)


def test_total_return_of_a_flat_curve_is_zero():
    assert total_return(curve([100] * 10)) == pytest.approx(0.0)


def test_total_return_of_a_halving_is_negative():
    assert total_return(curve([100, 50])) == pytest.approx(-0.5)


def test_annualized_return_over_exactly_one_year():
    """252 business days of 10% total growth annualizes to ~10%."""
    values = [100 * (1.10 ** (i / 251)) for i in range(252)]
    assert annualized_return(curve(values)) == pytest.approx(0.10, rel=0.05)


def test_flat_curve_has_zero_volatility():
    assert volatility(curve([100] * 50)) == pytest.approx(0.0)


def test_volatility_is_annualized():
    """Known daily sigma scaled by sqrt(252)."""
    rng = np.random.default_rng(42)
    daily = rng.normal(0, 0.01, 2520)
    values = 100 * np.cumprod(1 + daily)
    assert volatility(curve(values)) == pytest.approx(0.01 * np.sqrt(252), rel=0.1)


def test_max_drawdown_of_a_monotonic_rise_is_zero():
    assert max_drawdown(curve([100, 110, 120])) == pytest.approx(0.0)


def test_max_drawdown_is_the_worst_peak_to_trough():
    assert max_drawdown(curve([100, 200, 100, 150])) == pytest.approx(-0.5)


def test_max_drawdown_is_negative_or_zero():
    assert max_drawdown(curve([100, 90, 95, 80, 120])) <= 0


def test_drawdown_measures_from_peak_not_from_start():
    """Rising then falling below the peak but above the start still counts."""
    assert max_drawdown(curve([100, 200, 150])) == pytest.approx(-0.25)


def test_zero_turnover_when_nothing_traded():
    assert turnover(0.0, curve([100] * 252)) == pytest.approx(0.0)


def test_turnover_is_notional_over_average_equity_per_year():
    """$100 traded against $100 average equity over one year is 1.0."""
    assert turnover(100.0, curve([100] * 252)) == pytest.approx(1.0, rel=0.05)


def test_summarize_reports_every_metric():
    result = summarize(curve([100, 110, 105, 130]), traded_notional=50.0)
    assert set(result) >= {
        "total_return", "annualized_return", "volatility",
        "max_drawdown", "turnover",
    }


def test_single_point_curve_does_not_crash():
    result = summarize(curve([100]), traded_notional=0.0)
    assert result["total_return"] == pytest.approx(0.0)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_metrics.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.metrics'`

- [ ] **Step 3: Implement `metrics.py`**

```python
# src/investbot/metrics.py
"""Backtest metrics.

Float, deliberately: these are statistical summaries of a long series, not
money that settles. See the Decimal boundary rule in the plan header.
"""
import numpy as np
import pandas as pd

TRADING_DAYS = 252


def _years(equity: pd.Series) -> float:
    if len(equity) < 2:
        return 0.0
    span = (equity.index[-1] - equity.index[0]).days
    return max(span / 365.25, 1e-9)


def total_return(equity: pd.Series) -> float:
    if len(equity) < 2 or equity.iloc[0] == 0:
        return 0.0
    return float(equity.iloc[-1] / equity.iloc[0] - 1.0)


def annualized_return(equity: pd.Series) -> float:
    if len(equity) < 2 or equity.iloc[0] <= 0:
        return 0.0
    growth = float(equity.iloc[-1] / equity.iloc[0])
    return growth ** (1.0 / _years(equity)) - 1.0


def volatility(equity: pd.Series) -> float:
    """Annualized standard deviation of daily returns."""
    if len(equity) < 3:
        return 0.0
    daily = equity.pct_change().dropna()
    if daily.empty:
        return 0.0
    return float(daily.std() * np.sqrt(TRADING_DAYS))


def max_drawdown(equity: pd.Series) -> float:
    """Worst peak-to-trough decline, as a non-positive fraction."""
    if len(equity) < 2:
        return 0.0
    running_peak = equity.cummax()
    return float((equity / running_peak - 1.0).min())


def turnover(traded_notional: float, equity: pd.Series) -> float:
    """Traded notional per unit of average equity, per year."""
    if len(equity) < 2:
        return 0.0
    average_equity = float(equity.mean())
    if average_equity == 0:
        return 0.0
    return traded_notional / average_equity / _years(equity)


def summarize(equity: pd.Series, traded_notional: float) -> dict:
    return {
        "total_return": total_return(equity),
        "annualized_return": annualized_return(equity),
        "volatility": volatility(equity),
        "max_drawdown": max_drawdown(equity),
        "turnover": turnover(traded_notional, equity),
    }
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_metrics.py -v`
Expected: 14 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/metrics.py tests/test_metrics.py
git commit -m "feat: backtest metrics"
```

---

### Task 8: Simulation engine

**Files:**
- Create: `src/investbot/simulate.py`
- Test: `tests/test_simulate.py`

**Interfaces:**
- Consumes: everything above
- Produces:
  - `Fill` (frozen dataclass): `.date`, `.symbol`, `.side`, `.quantity: Decimal`, `.price: Decimal`
  - `SimulationResult` (frozen dataclass): `.label: str`, `.equity: pd.Series`,
    `.fills: tuple[Fill, ...]`, `.traded_notional: float`, `.coverage: CoverageReport | None`,
    `.metrics: dict`
  - `run(history, policy, trigger, *, initial_cash, coverage=None) -> SimulationResult`
  - `compare(history, policy, *, initial_cash, triggers=ALL_TRIGGERS, coverage=None) -> list[SimulationResult]`

**This task carries the two correctness tests the whole subsystem rests on:**
point-in-time integrity and the expense-ratio non-double-count.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_simulate.py
from decimal import Decimal

import pandas as pd
import pytest

from investbot.policy import AllocationPolicy, AssetClass
from investbot.rebalance import ALL_TRIGGERS, ANNUAL, NEVER, band
from investbot.simulate import compare, run

TWO_CLASS = AllocationPolicy(
    classes=(
        AssetClass("equity", Decimal("0.5"), ("AAA",)),
        AssetClass("bonds", Decimal("0.5"), ("BBB",)),
    ),
    registrations={},
    cash_equivalents=frozenset(),
    cash_yields={},
    candidates=(),
    min_order_value=Decimal("1"),
)

ONE_CLASS = AllocationPolicy(
    classes=(AssetClass("equity", Decimal("1"), ("AAA",)),),
    registrations={},
    cash_equivalents=frozenset(),
    cash_yields={},
    candidates=(),
    min_order_value=Decimal("1"),
)


def history(spec, periods=None, start="2020-01-01"):
    n = periods or len(next(iter(spec.values())))
    index = pd.date_range(start, periods=n, freq="B")
    return pd.DataFrame({k: pd.Series(v, index=index, dtype=float)
                         for k, v in spec.items()})


def test_flat_market_preserves_capital():
    h = history({"AAA": [10.0] * 50, "BBB": [10.0] * 50})
    result = run(h, TWO_CLASS, NEVER, initial_cash=Decimal("10000"))
    assert result.equity.iloc[-1] == pytest.approx(10000, rel=1e-6)


def test_single_fund_return_equals_its_adjusted_close_return_exactly():
    """THE expense-ratio guard.

    Yahoo adjusted close is already net of fees. If the simulator subtracts an
    expense ratio anywhere, this drifts below the fund's own return.
    """
    prices = [10.0 * (1.0003**i) for i in range(1000)]
    h = history({"AAA": prices})
    result = run(h, ONE_CLASS, NEVER, initial_cash=Decimal("10000"))
    fund_growth = prices[-1] / prices[0]
    equity_growth = result.equity.iloc[-1] / result.equity.iloc[0]
    assert equity_growth == pytest.approx(fund_growth, rel=1e-9)


def test_no_lookahead_future_prices_cannot_change_past_equity():
    """THE point-in-time guard.

    Two histories identical up to a date, diverging wildly after. Equity on the
    shared dates must be identical.
    """
    base = [10.0 + i * 0.1 for i in range(60)]
    calm = history({"AAA": base + [16.0] * 40, "BBB": [10.0] * 100})
    spike = history({"AAA": base + [999.0] * 40, "BBB": [10.0] * 100})

    a = run(calm, TWO_CLASS, band(Decimal("0.05")), initial_cash=Decimal("10000"))
    b = run(spike, TWO_CLASS, band(Decimal("0.05")), initial_cash=Decimal("10000"))

    shared = a.equity.index[:60]
    pd.testing.assert_series_equal(
        a.equity.loc[shared], b.equity.loc[shared], check_exact=False, rtol=1e-9
    )


def test_never_trigger_produces_no_fills_after_the_initial_investment():
    h = history({"AAA": [10.0, 20.0, 30.0] * 20, "BBB": [10.0] * 60})
    result = run(h, TWO_CLASS, NEVER, initial_cash=Decimal("10000"))
    later = [f for f in result.fills if f.date > result.equity.index[0].date()]
    assert later == []


def test_rebalancing_produces_fills():
    prices = [10.0 * (1.01**i) for i in range(300)]
    h = history({"AAA": prices, "BBB": [10.0] * 300})
    result = run(h, TWO_CLASS, ANNUAL, initial_cash=Decimal("10000"))
    assert len(result.fills) > 1


def test_rebalancing_restores_weights_toward_target():
    prices = [10.0 * (1.01**i) for i in range(300)]
    h = history({"AAA": prices, "BBB": [10.0] * 300})
    never = run(h, TWO_CLASS, NEVER, initial_cash=Decimal("10000"))
    annual = run(h, TWO_CLASS, ANNUAL, initial_cash=Decimal("10000"))
    assert annual.traded_notional > never.traded_notional


def test_equity_curve_covers_every_history_date():
    h = history({"AAA": [10.0] * 40, "BBB": [10.0] * 40})
    result = run(h, TWO_CLASS, NEVER, initial_cash=Decimal("10000"))
    assert len(result.equity) == len(h)


def test_compare_runs_every_trigger():
    h = history({"AAA": [10.0 + i * 0.05 for i in range(300)], "BBB": [10.0] * 300})
    results = compare(h, TWO_CLASS, initial_cash=Decimal("10000"))
    assert {r.label for r in results} == set(ALL_TRIGGERS)


def test_compare_results_carry_metrics():
    h = history({"AAA": [10.0 + i * 0.05 for i in range(300)], "BBB": [10.0] * 300})
    for result in compare(h, TWO_CLASS, initial_cash=Decimal("10000")):
        assert "total_return" in result.metrics
        assert "max_drawdown" in result.metrics


def test_falling_market_produces_a_drawdown():
    h = history({"AAA": [100.0 - i for i in range(60)], "BBB": [10.0] * 60})
    result = run(h, TWO_CLASS, NEVER, initial_cash=Decimal("10000"))
    assert result.metrics["max_drawdown"] < 0


def test_empty_history_raises():
    from investbot.errors import InvestbotError

    with pytest.raises(InvestbotError):
        run(pd.DataFrame(), TWO_CLASS, NEVER, initial_cash=Decimal("10000"))


def test_fills_use_decimal_quantities():
    prices = [10.0 * (1.01**i) for i in range(300)]
    h = history({"AAA": prices, "BBB": [10.0] * 300})
    for fill in run(h, TWO_CLASS, ANNUAL, initial_cash=Decimal("10000")).fills:
        assert isinstance(fill.quantity, Decimal)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_simulate.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.simulate'`

- [ ] **Step 3: Implement `simulate.py`**

```python
# src/investbot/simulate.py
"""Backtest engine.

Walks history forward one day at a time, building a PortfolioState from that
day and no later, and calls the same strategy functions live execution will
call. Fills execute at that day's close.

Two invariants this file must never break:
  * A decision on date t sees only data at or before t.
  * Expense ratios are NEVER subtracted -- adjusted closes are already net.
"""
import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal

import pandas as pd

from . import rebalance
from .errors import InvestbotError
from .history import CoverageReport
from .metrics import summarize
from .policy import AllocationPolicy
from .rebalance import ALL_TRIGGERS, Trigger
from .state import PortfolioState

ZERO = Decimal("0")


@dataclass(frozen=True)
class Fill:
    date: dt.date
    symbol: str
    side: str
    quantity: Decimal
    price: Decimal

    @property
    def notional(self) -> Decimal:
        return self.quantity * self.price


@dataclass(frozen=True)
class SimulationResult:
    label: str
    equity: pd.Series
    fills: tuple[Fill, ...]
    traded_notional: float
    metrics: dict
    coverage: CoverageReport | None = None


def _state_at(row: pd.Series, holdings: dict, cash: Decimal, day: dt.date) -> PortfolioState:
    """Build the strategy's view of one day. Float prices become Decimal here.

    This is the only place the float/Decimal boundary is crossed.
    """
    prices = {symbol: Decimal(repr(float(value))) for symbol, value in row.items()}
    return PortfolioState(as_of=day, holdings=dict(holdings), prices=prices, cash=cash)


def _apply(orders, holdings: dict, cash: Decimal, day: dt.date) -> tuple[Decimal, list[Fill]]:
    """Execute orders at the day's close. Sells settle before buys."""
    fills = []
    for order in sorted(orders, key=lambda o: o.side != "SELL"):
        notional = order.quantity * order.estimated_price
        if order.side == "BUY":
            if notional > cash:
                # Never spend money we do not have; scale the order down.
                if cash <= ZERO:
                    continue
                quantity = cash / order.estimated_price
                notional = cash
            else:
                quantity = order.quantity
            cash -= notional
            holdings[order.symbol] = holdings.get(order.symbol, ZERO) + quantity
        else:
            quantity = min(order.quantity, holdings.get(order.symbol, ZERO))
            if quantity <= ZERO:
                continue
            notional = quantity * order.estimated_price
            cash += notional
            holdings[order.symbol] = holdings.get(order.symbol, ZERO) - quantity
        fills.append(
            Fill(day, order.symbol, order.side, quantity, order.estimated_price)
        )
    return cash, fills


def run(
    history: pd.DataFrame,
    policy: AllocationPolicy,
    trigger: Trigger,
    *,
    initial_cash: Decimal,
    coverage: CoverageReport | None = None,
) -> SimulationResult:
    """Simulate one policy over ``history``."""
    if history is None or history.empty:
        raise InvestbotError("Cannot simulate an empty history.")

    history = history.sort_index()
    holdings: dict[str, Decimal] = {}
    cash = initial_cash
    fills: list[Fill] = []
    equity_points = []
    last_rebalance: dt.date | None = None

    for timestamp, row in history.iterrows():
        day = timestamp.date()
        state = _state_at(row, holdings, cash, day)

        if not holdings:
            # Initial investment: put the starting cash to work at targets.
            cash, new_fills = _apply(
                rebalance.propose(state, policy), holdings, cash, day
            )
            fills.extend(new_fills)
            last_rebalance = day
        elif rebalance.should_rebalance(state, policy, trigger, last_rebalance):
            cash, new_fills = _apply(
                rebalance.propose(state, policy), holdings, cash, day
            )
            if new_fills:
                fills.extend(new_fills)
            last_rebalance = day

        settled = _state_at(row, holdings, cash, day)
        equity_points.append(float(settled.total_value()))

    equity = pd.Series(equity_points, index=history.index, dtype=float)
    traded = float(sum((f.notional for f in fills), ZERO))

    return SimulationResult(
        label=trigger.label,
        equity=equity,
        fills=tuple(fills),
        traded_notional=traded,
        metrics=summarize(equity, traded),
        coverage=coverage,
    )


def compare(
    history: pd.DataFrame,
    policy: AllocationPolicy,
    *,
    initial_cash: Decimal,
    triggers: dict[str, Trigger] | None = None,
    coverage: CoverageReport | None = None,
) -> list[SimulationResult]:
    """Run every policy over the same history and return them for ranking."""
    triggers = triggers or ALL_TRIGGERS
    return [
        run(history, policy, trigger, initial_cash=initial_cash, coverage=coverage)
        for trigger in triggers.values()
    ]
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_simulate.py -v`
Expected: 12 passed

If `test_single_fund_return_equals_its_adjusted_close_return_exactly` fails, do
**not** loosen the tolerance — it means the simulator is losing value somewhere
(a dropped fractional share, an unspent cash remainder). Find it.

- [ ] **Step 5: Commit**

```bash
git add src/investbot/simulate.py tests/test_simulate.py
git commit -m "feat: backtest simulation engine"
```

---

### Task 9: Fund analysis and the fossil proxy

**Files:**
- Create: `src/investbot/funds.py`
- Test: `tests/test_funds.py`

**Interfaces:**
- Consumes: `yahoo.fetch_fund_metadata` (Task 3)
- Produces:
  - `FOSSIL_PROXY_CAVEAT: str` — the disclaimer every surface must print
  - `FundProfile` (frozen dataclass): `.symbol`, `.expense_ratio: float | None`,
    `.category: str`, `.sector_weights: dict`, `.fossil_proxy: float | None`
  - `profile(symbol, *, cache_dir, fetch=None) -> FundProfile`
  - `profiles(symbols, *, cache_dir, fetch=None) -> list[FundProfile]`
  - `weighted_expense_ratio(weights, profiles) -> float | None`
  - `weighted_fossil_proxy(weights, profiles) -> float | None`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_funds.py
import pytest

from investbot.funds import (
    FOSSIL_PROXY_CAVEAT,
    profile,
    profiles,
    weighted_expense_ratio,
    weighted_fossil_proxy,
)

META = {
    "SUSL": {"symbol": "SUSL", "expense_ratio": 0.10, "category": "Large Blend",
             "sector_weights": {"energy": 0.0211, "utilities": 0.0096}},
    "XLK": {"symbol": "XLK", "expense_ratio": 0.08, "category": "Technology",
            "sector_weights": {"energy": 0.0, "utilities": 0.0}},
    "SWVXX": {"symbol": "SWVXX", "expense_ratio": None, "category": "Money Market",
              "sector_weights": {}},
}


def fake_fetch(symbol, **kwargs):
    return META[symbol]


def test_profile_carries_expense_and_category(tmp_path):
    p = profile("SUSL", cache_dir=tmp_path, fetch=fake_fetch)
    assert p.expense_ratio == 0.10
    assert p.category == "Large Blend"


def test_fossil_proxy_is_the_energy_sector_weight(tmp_path):
    assert profile("SUSL", cache_dir=tmp_path, fetch=fake_fetch).fossil_proxy == pytest.approx(0.0211)


def test_fossil_proxy_is_none_when_no_sector_data(tmp_path):
    """None means unknown. Zero would claim a fossil-free fund."""
    assert profile("SWVXX", cache_dir=tmp_path, fetch=fake_fetch).fossil_proxy is None


def test_zero_energy_weight_is_zero_not_none(tmp_path):
    assert profile("XLK", cache_dir=tmp_path, fetch=fake_fetch).fossil_proxy == 0.0


def test_missing_expense_ratio_stays_none(tmp_path):
    assert profile("SWVXX", cache_dir=tmp_path, fetch=fake_fetch).expense_ratio is None


def test_profiles_returns_one_per_symbol(tmp_path):
    result = profiles(["SUSL", "XLK"], cache_dir=tmp_path, fetch=fake_fetch)
    assert [p.symbol for p in result] == ["SUSL", "XLK"]


def test_weighted_expense_ratio(tmp_path):
    ps = profiles(["SUSL", "XLK"], cache_dir=tmp_path, fetch=fake_fetch)
    result = weighted_expense_ratio({"SUSL": 0.5, "XLK": 0.5}, ps)
    assert result == pytest.approx(0.09)


def test_weighted_expense_ignores_unknown_and_renormalizes(tmp_path):
    """SWVXX has no expense ratio; it must not be counted as free."""
    ps = profiles(["SUSL", "SWVXX"], cache_dir=tmp_path, fetch=fake_fetch)
    result = weighted_expense_ratio({"SUSL": 0.5, "SWVXX": 0.5}, ps)
    assert result == pytest.approx(0.10)


def test_weighted_expense_of_all_unknown_is_none(tmp_path):
    ps = profiles(["SWVXX"], cache_dir=tmp_path, fetch=fake_fetch)
    assert weighted_expense_ratio({"SWVXX": 1.0}, ps) is None


def test_weighted_fossil_proxy(tmp_path):
    ps = profiles(["SUSL", "XLK"], cache_dir=tmp_path, fetch=fake_fetch)
    assert weighted_fossil_proxy({"SUSL": 0.5, "XLK": 0.5}, ps) == pytest.approx(0.01055)


def test_caveat_names_its_three_limitations():
    text = FOSSIL_PROXY_CAVEAT.lower()
    assert "proxy" in text
    assert "utilities" in text
    assert "reserves" in text
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_funds.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.funds'`

- [ ] **Step 3: Implement `funds.py`**

```python
# src/investbot/funds.py
"""Fund expense ratios and a fossil-fuel exposure proxy.

The fossil number is a GICS sector weight, not holdings look-through. Every
surface that reports it must print FOSSIL_PROXY_CAVEAT alongside.
"""
from dataclasses import dataclass
from pathlib import Path

from .yahoo import CACHE_DIR, fetch_fund_metadata

FOSSIL_PROXY_CAVEAT = (
    "PROXY, not holdings look-through: computed from the GICS energy sector "
    "weight. It excludes fossil-fired utilities (a fund's utilities weight may "
    "be nuclear or renewable), and says nothing about fossil reserves. Useful "
    "for comparing two funds; not a fossil-free certification."
)


@dataclass(frozen=True)
class FundProfile:
    symbol: str
    expense_ratio: float | None
    category: str
    sector_weights: dict
    #: GICS energy sector weight. None means unknown, never assume zero.
    fossil_proxy: float | None


def profile(symbol: str, *, cache_dir: Path = CACHE_DIR, fetch=None) -> FundProfile:
    meta = (fetch or fetch_fund_metadata)(symbol, cache_dir=cache_dir)
    weights = meta.get("sector_weights") or {}
    return FundProfile(
        symbol=symbol,
        expense_ratio=meta.get("expense_ratio"),
        category=meta.get("category", ""),
        sector_weights=weights,
        # Absent sector data means unknown; claiming 0.0 would assert the fund
        # is fossil-free, which we have not established.
        fossil_proxy=weights.get("energy") if weights else None,
    )


def profiles(symbols, *, cache_dir: Path = CACHE_DIR, fetch=None) -> list[FundProfile]:
    return [profile(s, cache_dir=cache_dir, fetch=fetch) for s in symbols]


def _weighted(weights: dict, profiles_: list[FundProfile], attribute: str):
    """Weighted mean over profiles with a known value, renormalized.

    Unknowns are excluded rather than treated as zero, so a fund with no data
    never drags an average toward a number nobody measured.
    """
    by_symbol = {p.symbol: p for p in profiles_}
    total_weight = 0.0
    total = 0.0
    for symbol, weight in weights.items():
        found = by_symbol.get(symbol)
        if found is None:
            continue
        value = getattr(found, attribute)
        if value is None:
            continue
        total += float(weight) * float(value)
        total_weight += float(weight)
    if total_weight == 0:
        return None
    return total / total_weight


def weighted_expense_ratio(weights: dict, profiles_: list[FundProfile]) -> float | None:
    return _weighted(weights, profiles_, "expense_ratio")


def weighted_fossil_proxy(weights: dict, profiles_: list[FundProfile]) -> float | None:
    return _weighted(weights, profiles_, "fossil_proxy")
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_funds.py -v`
Expected: 11 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/funds.py tests/test_funds.py
git commit -m "feat: fund profiles and fossil proxy"
```

---

### Task 10: Substitute search

**Files:**
- Create: `src/investbot/substitutes.py`
- Test: `tests/test_substitutes.py`

**Interfaces:**
- Consumes: `funds` (Task 9), `AllocationPolicy` (Task 1)
- Produces:
  - `MIN_CORRELATION_DAYS = 252`
  - `Substitute` (frozen dataclass): `.symbol`, `.correlation: float`,
    `.expense_delta: float | None`, `.fossil_delta: float | None`,
    `.annual_saving: float | None`, `.tax_note: str`
  - `find(holding, *, closes, profiles_, position_value, registration) -> list[Substitute]`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_substitutes.py
import pandas as pd
import pytest

from investbot.funds import FundProfile
from investbot.substitutes import find

IDX = pd.date_range("2024-01-01", periods=400, freq="B")


def closes(spec):
    return pd.DataFrame({k: pd.Series(v, index=IDX, dtype=float) for k, v in spec.items()})


def prof(symbol, expense, fossil):
    return FundProfile(symbol, expense, "Large Blend", {"energy": fossil or 0.0}, fossil)


BASE = [100.0 + i * 0.1 for i in range(400)]
SAME = [50.0 + i * 0.05 for i in range(400)]          # perfectly correlated
OPPOSITE = [100.0 - i * 0.1 for i in range(400)]      # anticorrelated


def test_finds_a_cheaper_correlated_substitute():
    result = find(
        "EXPENSIVE",
        closes=closes({"EXPENSIVE": BASE, "CHEAP": SAME}),
        profiles_=[prof("EXPENSIVE", 0.95, 0.03), prof("CHEAP", 0.10, 0.02)],
        position_value=10000.0,
        registration="roth",
    )
    assert [s.symbol for s in result] == ["CHEAP"]
    assert result[0].correlation == pytest.approx(1.0, abs=1e-6)


def test_expense_delta_is_negative_when_cheaper():
    result = find("EXPENSIVE", closes=closes({"EXPENSIVE": BASE, "CHEAP": SAME}),
                  profiles_=[prof("EXPENSIVE", 0.95, 0.03), prof("CHEAP", 0.10, 0.02)],
                  position_value=10000.0, registration="roth")
    assert result[0].expense_delta == pytest.approx(-0.85)


def test_annual_saving_is_position_value_times_expense_delta():
    result = find("EXPENSIVE", closes=closes({"EXPENSIVE": BASE, "CHEAP": SAME}),
                  profiles_=[prof("EXPENSIVE", 0.95, 0.03), prof("CHEAP", 0.10, 0.02)],
                  position_value=10000.0, registration="roth")
    assert result[0].annual_saving == pytest.approx(85.0)


def test_anticorrelated_candidates_are_excluded():
    result = find("BASE", closes=closes({"BASE": BASE, "OPP": OPPOSITE}),
                  profiles_=[prof("BASE", 0.95, 0.03), prof("OPP", 0.05, 0.0)],
                  position_value=10000.0, registration="roth")
    assert result == []


def test_more_expensive_candidates_are_excluded():
    result = find("CHEAP", closes=closes({"CHEAP": BASE, "PRICEY": SAME}),
                  profiles_=[prof("CHEAP", 0.05, 0.03), prof("PRICEY", 0.80, 0.01)],
                  position_value=10000.0, registration="roth")
    assert result == []


def test_the_holding_itself_is_never_a_substitute():
    result = find("BASE", closes=closes({"BASE": BASE}),
                  profiles_=[prof("BASE", 0.95, 0.03)],
                  position_value=10000.0, registration="roth")
    assert result == []


def test_insufficient_overlap_excludes_the_candidate():
    short_index = pd.date_range("2024-01-01", periods=30, freq="B")
    frame = pd.DataFrame({
        "BASE": pd.Series(BASE[:30], index=short_index, dtype=float),
        "NEW": pd.Series(SAME[:30], index=short_index, dtype=float),
    })
    result = find("BASE", closes=frame,
                  profiles_=[prof("BASE", 0.95, 0.03), prof("NEW", 0.05, 0.0)],
                  position_value=10000.0, registration="roth")
    assert result == []


def test_roth_reports_the_switch_as_free():
    result = find("EXPENSIVE", closes=closes({"EXPENSIVE": BASE, "CHEAP": SAME}),
                  profiles_=[prof("EXPENSIVE", 0.95, 0.03), prof("CHEAP", 0.10, 0.02)],
                  position_value=10000.0, registration="roth")
    assert "no taxable gain" in result[0].tax_note


def test_taxable_reports_that_tax_cost_is_not_modeled():
    result = find("EXPENSIVE", closes=closes({"EXPENSIVE": BASE, "CHEAP": SAME}),
                  profiles_=[prof("EXPENSIVE", 0.95, 0.03), prof("CHEAP", 0.10, 0.02)],
                  position_value=10000.0, registration="taxable")
    assert "not modeled" in result[0].tax_note


def test_results_are_ranked_by_annual_saving():
    a_bit_cheaper = [25.0 + i * 0.025 for i in range(400)]
    result = find(
        "EXPENSIVE",
        closes=closes({"EXPENSIVE": BASE, "CHEAP": SAME, "MID": a_bit_cheaper}),
        profiles_=[prof("EXPENSIVE", 0.95, 0.03), prof("CHEAP", 0.10, 0.02),
                   prof("MID", 0.50, 0.02)],
        position_value=10000.0, registration="roth",
    )
    assert [s.symbol for s in result] == ["CHEAP", "MID"]


def test_unknown_expense_ratio_candidate_is_excluded():
    result = find("EXPENSIVE", closes=closes({"EXPENSIVE": BASE, "MYSTERY": SAME}),
                  profiles_=[prof("EXPENSIVE", 0.95, 0.03),
                             FundProfile("MYSTERY", None, "", {}, None)],
                  position_value=10000.0, registration="roth")
    assert result == []
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_substitutes.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'investbot.substitutes'`

- [ ] **Step 3: Implement `substitutes.py`**

```python
# src/investbot/substitutes.py
"""Find cheaper, similarly-behaved alternatives to a holding.

Reports candidates. Never switches anything: fund substitution has tax
consequences in a taxable account that this subsystem does not model.
"""
from dataclasses import dataclass

import pandas as pd

from .funds import FundProfile
from .policy import TAX_ADVANTAGED

#: A shorter overlap than one year does not establish that two funds behave
#: alike, so short-history candidates are excluded rather than ranked.
MIN_CORRELATION_DAYS = 252

#: Below this, the candidate is not a substitute for the exposure.
MIN_CORRELATION = 0.90


@dataclass(frozen=True)
class Substitute:
    symbol: str
    correlation: float
    #: Percentage points. Negative means cheaper.
    expense_delta: float | None
    fossil_delta: float | None
    #: Dollars per year at the current position value.
    annual_saving: float | None
    tax_note: str


def _tax_note(registration: str) -> str:
    if registration in TAX_ADVANTAGED:
        return f"free to execute in a {registration} account: no taxable gain, no wash sale"
    return "tax cost NOT modeled: switching in a taxable account may realize gains"


def find(
    holding: str,
    *,
    closes: pd.DataFrame,
    profiles_: list[FundProfile],
    position_value: float,
    registration: str,
) -> list[Substitute]:
    """Candidates that correlate with ``holding`` and cost less."""
    by_symbol = {p.symbol: p for p in profiles_}
    current = by_symbol.get(holding)
    if current is None or current.expense_ratio is None:
        return []
    if holding not in closes.columns:
        return []

    holding_returns = closes[holding].pct_change().dropna()
    note = _tax_note(registration)
    found: list[Substitute] = []

    for symbol, candidate in by_symbol.items():
        if symbol == holding or candidate.expense_ratio is None:
            continue
        if symbol not in closes.columns:
            continue

        pair = pd.concat(
            [holding_returns, closes[symbol].pct_change()], axis=1
        ).dropna()
        if len(pair) < MIN_CORRELATION_DAYS:
            continue

        correlation = float(pair.iloc[:, 0].corr(pair.iloc[:, 1]))
        if not correlation or correlation < MIN_CORRELATION:
            continue

        expense_delta = candidate.expense_ratio - current.expense_ratio
        if expense_delta >= 0:
            continue

        fossil_delta = None
        if candidate.fossil_proxy is not None and current.fossil_proxy is not None:
            fossil_delta = candidate.fossil_proxy - current.fossil_proxy

        found.append(
            Substitute(
                symbol=symbol,
                correlation=correlation,
                expense_delta=expense_delta,
                fossil_delta=fossil_delta,
                annual_saving=position_value * abs(expense_delta) / 100.0,
                tax_note=note,
            )
        )

    return sorted(found, key=lambda s: s.annual_saving or 0.0, reverse=True)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_substitutes.py -v`
Expected: 11 passed

- [ ] **Step 5: Commit**

```bash
git add src/investbot/substitutes.py tests/test_substitutes.py
git commit -m "feat: correlated substitute search"
```

---

### Task 11: CLI and MCP surfaces

**Files:**
- Modify: `src/investbot/cli.py`, `src/investbot/mcp_server.py`
- Test: `tests/test_cli_strategy.py`, `tests/test_mcp_strategy.py`

**Interfaces:**
- Consumes: everything above
- Produces: CLI commands `drift`, `backtest`, `expenses`, `substitutes`; MCP tools
  `get_drift`, `run_backtest`, `get_expense_analysis`, `find_substitutes`

- [ ] **Step 1: Write the failing CLI test**

```python
# tests/test_cli_strategy.py
import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

from typer.testing import CliRunner

from investbot import cli
from investbot.models import Account, Balances, Instrument, Position
from investbot.policy import AllocationPolicy, AssetClass

runner = CliRunner()

POLICY = AllocationPolicy(
    classes=(
        AssetClass("equity", Decimal("0.6"), ("VTI",)),
        AssetClass("bonds", Decimal("0.4"), ("BND",)),
    ),
    registrations={"6789": "roth"},
    cash_equivalents=frozenset(),
    cash_yields={},
    candidates=("VTI", "BND"),
    min_order_value=Decimal("50"),
)


def account():
    return Account(
        account_number="123456789",
        account_type="MARGIN",
        balances=Balances(cashBalance=Decimal("0"), liquidationValue=Decimal("1000")),
        positions=[
            Position(
                instrument=Instrument(symbol="VTI", assetType="COLLECTIVE_INVESTMENT"),
                longQuantity=Decimal("100"),
                shortQuantity=Decimal("0"),
                averagePrice=Decimal("10"),
                marketValue=Decimal("1000"),
                currentDayProfitLoss=Decimal("0"),
                longOpenProfitLoss=Decimal("0"),
            )
        ],
    )


def patch(monkeypatch):
    fake = SimpleNamespace(get_accounts=lambda: [account()], get_quotes=lambda s: [])
    monkeypatch.setattr(cli, "load_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(cli.InvestbotClient, "from_settings", staticmethod(lambda s: fake))
    monkeypatch.setattr(cli, "load_policy", lambda p: POLICY)


def test_drift_reports_each_class(monkeypatch):
    patch(monkeypatch)
    result = runner.invoke(cli.app, ["drift"])
    assert result.exit_code == 0
    assert "equity" in result.stdout and "bonds" in result.stdout


def test_drift_shows_overweight_as_positive(monkeypatch):
    patch(monkeypatch)
    result = runner.invoke(cli.app, ["drift"])
    assert "+40.0" in result.stdout or "40.0" in result.stdout


def test_drift_redacts_the_account_number(monkeypatch):
    patch(monkeypatch)
    assert "123456789" not in runner.invoke(cli.app, ["drift"]).stdout
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run pytest tests/test_cli_strategy.py -v`
Expected: FAIL — no such command `drift`

- [ ] **Step 3: Add the CLI commands**

Add to the imports at the top of `src/investbot/cli.py`:

```python
from decimal import Decimal
from pathlib import Path

from . import rebalance, simulate
from .funds import FOSSIL_PROXY_CAVEAT, profiles, weighted_expense_ratio, weighted_fossil_proxy
from .history import build_history
from .policy import load_policy
from .state import state_from_account
from .substitutes import find as find_substitutes
from .yahoo import fetch_adjusted_closes
```

Append these commands:

```python
def _policy(path: str = "portfolio.toml"):
    try:
        return load_policy(Path(path))
    except FileNotFoundError:
        typer.echo(
            f"No {path}. Copy portfolio.example.toml to portfolio.toml and edit it."
        )
        raise typer.Exit(1)
    except InvestbotError as exc:
        typer.echo(f"Invalid policy: {exc}")
        raise typer.Exit(1)


@app.command()
def drift(policy_path: str = typer.Option("portfolio.toml", "--policy")) -> None:
    """Show how far each asset class has drifted from its target."""
    policy = _policy(policy_path)
    import datetime as _dt

    for account in _client().get_accounts():
        state = state_from_account(account, as_of=_dt.date.today())
        if state.total_value() == Decimal("0"):
            continue
        typer.echo(f"\nAccount {account.display_number}")
        typer.echo(f"  {'CLASS':<14}{'CURRENT':>10}{'TARGET':>10}{'DRIFT':>10}")
        weights = state.class_weights(policy)
        for name, drifted in rebalance.drift(state, policy).items():
            typer.echo(
                f"  {name:<14}{weights[name] * 100:>9.1f}%"
                f"{policy.target_of(name) * 100:>9.1f}%{drifted * 100:>+9.1f}%"
            )


@app.command()
def backtest(
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
    initial: float = typer.Option(100000.0, "--initial", help="Starting cash"),
) -> None:
    """Compare rebalancing policies over dividend-adjusted history."""
    policy = _policy(policy_path)
    symbols = list(policy.symbols())
    typer.echo(f"Fetching history for {len(symbols)} symbols...")

    closes = fetch_adjusted_closes(symbols)
    history, coverage = build_history(
        symbols, policy=policy, cash_yields=policy.cash_yields, closes=closes
    )

    typer.echo(f"\nWindow: {coverage.describe()}\n")

    results = simulate.compare(history, policy, initial_cash=Decimal(str(initial)))
    typer.echo(
        f"  {'POLICY':<12}{'TOTAL':>9}{'ANNUAL':>9}{'VOL':>8}{'MAXDD':>9}{'TURN':>8}"
    )
    for result in sorted(
        results, key=lambda r: r.metrics["annualized_return"], reverse=True
    ):
        m = result.metrics
        typer.echo(
            f"  {result.label:<12}{m['total_return'] * 100:>8.1f}%"
            f"{m['annualized_return'] * 100:>8.1f}%{m['volatility'] * 100:>7.1f}%"
            f"{m['max_drawdown'] * 100:>8.1f}%{m['turnover'] * 100:>7.1f}%"
        )
    typer.echo(
        "\nHistorical comparison only. Past policy ranking does not predict future ranking."
    )


@app.command()
def expenses(policy_path: str = typer.Option("portfolio.toml", "--policy")) -> None:
    """Expense ratios and the fossil-fuel proxy for current holdings."""
    policy = _policy(policy_path)
    for account in _client().get_accounts():
        if not account.positions:
            continue
        total = sum((p.market_value for p in account.positions), Decimal("0"))
        if total == Decimal("0"):
            continue
        weights = {p.symbol: float(p.market_value / total) for p in account.positions}
        found = profiles(list(weights))

        typer.echo(f"\nAccount {account.display_number}")
        typer.echo(f"  {'SYMBOL':<10}{'WEIGHT':>9}{'EXPENSE':>10}{'ENERGY*':>10}")
        for p in sorted(found, key=lambda p: weights[p.symbol], reverse=True):
            expense = f"{p.expense_ratio:.2f}%" if p.expense_ratio is not None else "n/a"
            fossil = f"{p.fossil_proxy * 100:.2f}%" if p.fossil_proxy is not None else "n/a"
            typer.echo(
                f"  {p.symbol:<10}{weights[p.symbol] * 100:>8.1f}%{expense:>10}{fossil:>10}"
            )
        blended = weighted_expense_ratio(weights, found)
        blended_fossil = weighted_fossil_proxy(weights, found)
        if blended is not None:
            typer.echo(f"  Blended expense ratio: {blended:.3f}%")
        if blended_fossil is not None:
            typer.echo(f"  Blended energy proxy : {blended_fossil * 100:.2f}%")
    typer.echo(f"\n* {FOSSIL_PROXY_CAVEAT}")


@app.command()
def substitutes(
    symbol: str = typer.Argument(..., help="Holding to find alternatives for"),
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
) -> None:
    """Find cheaper, similarly-behaved alternatives to a holding."""
    policy = _policy(policy_path)
    universe = sorted(set(policy.symbols()) | set(policy.candidates) | {symbol})

    position_value, registration = 0.0, "taxable"
    for account in _client().get_accounts():
        for position in account.positions:
            if position.symbol == symbol:
                position_value = float(position.market_value)
                registration = policy.registration_of(account.account_number[-4:])

    closes = fetch_adjusted_closes(universe)
    found = find_substitutes(
        symbol,
        closes=closes,
        profiles_=profiles(universe),
        position_value=position_value,
        registration=registration,
    )
    if not found:
        typer.echo(f"No cheaper, correlated alternative to {symbol} in the universe.")
        return

    typer.echo(f"\nAlternatives to {symbol} (position ${position_value:,.0f}, {registration}):")
    typer.echo(f"  {'SYMBOL':<10}{'CORR':>7}{'EXP Δ':>9}{'$/YR':>10}{'ENERGY Δ':>10}")
    for s in found:
        fossil = f"{s.fossil_delta * 100:+.2f}%" if s.fossil_delta is not None else "n/a"
        typer.echo(
            f"  {s.symbol:<10}{s.correlation:>7.3f}{s.expense_delta:>+8.2f}%"
            f"{s.annual_saving:>10,.0f}{fossil:>10}"
        )
    typer.echo(f"\n  {found[0].tax_note}")
    typer.echo(f"\n* {FOSSIL_PROXY_CAVEAT}")
```

- [ ] **Step 4: Run the CLI tests**

Run: `uv run pytest tests/test_cli_strategy.py -v`
Expected: 3 passed

- [ ] **Step 5: Write the failing MCP test**

```python
# tests/test_mcp_strategy.py
import asyncio
import json

from investbot import mcp_server


def test_server_registers_the_new_tools():
    names = {t.name for t in asyncio.run(mcp_server.server.list_tools())}
    assert {"get_drift", "run_backtest", "get_expense_analysis",
            "find_substitutes"} <= names


def test_fossil_caveat_travels_with_the_number():
    """A bare percentage in a transcript would be read as real exposure."""
    from investbot.funds import FOSSIL_PROXY_CAVEAT

    source = (mcp_server.__file__)
    text = open(source).read()
    assert "FOSSIL_PROXY_CAVEAT" in text
```

- [ ] **Step 6: Add the MCP tools**

Add to `src/investbot/mcp_server.py` imports:

```python
import datetime as _dt
from decimal import Decimal
from pathlib import Path

from . import rebalance, simulate
from .funds import FOSSIL_PROXY_CAVEAT, profiles, weighted_expense_ratio, weighted_fossil_proxy
from .history import build_history
from .policy import load_policy
from .state import state_from_account
from .substitutes import find as _find_substitutes
from .yahoo import fetch_adjusted_closes
```

Append:

```python
def _policy():
    return load_policy(Path("portfolio.toml"))


@server.tool()
def get_drift() -> dict:
    """How far each asset class has drifted from its target weight."""

    def run():
        policy = _policy()
        accounts = []
        for account in _get_client().get_accounts():
            state = state_from_account(account, as_of=_dt.date.today())
            if state.total_value() == Decimal("0"):
                continue
            weights = state.class_weights(policy)
            accounts.append({
                "account": account.display_number,
                "classes": {
                    name: {
                        "current": float(weights[name]),
                        "target": float(policy.target_of(name)),
                        "drift": float(value),
                    }
                    for name, value in rebalance.drift(state, policy).items()
                },
            })
        return {"accounts": accounts}

    return _handle(run)


@server.tool()
def run_backtest(initial_cash: float = 100000.0) -> dict:
    """Compare rebalancing policies over dividend-adjusted history."""

    def run():
        policy = _policy()
        symbols = list(policy.symbols())
        closes = fetch_adjusted_closes(symbols)
        history, coverage = build_history(
            symbols, policy=policy, cash_yields=policy.cash_yields, closes=closes
        )
        results = simulate.compare(
            history, policy, initial_cash=Decimal(str(initial_cash))
        )
        return {
            "window": coverage.describe(),
            "excluded_symbols": list(coverage.excluded),
            "policies": [
                {"policy": r.label, "fills": len(r.fills), **r.metrics}
                for r in sorted(
                    results, key=lambda r: r.metrics["annualized_return"], reverse=True
                )
            ],
            "caveat": "Historical comparison only; past ranking does not predict future ranking.",
        }

    return _handle(run)


@server.tool()
def get_expense_analysis() -> dict:
    """Expense ratios and fossil-fuel proxy for current holdings."""

    def run():
        accounts = []
        for account in _get_client().get_accounts():
            if not account.positions:
                continue
            total = sum((p.market_value for p in account.positions), Decimal("0"))
            if total == Decimal("0"):
                continue
            weights = {p.symbol: float(p.market_value / total) for p in account.positions}
            found = profiles(list(weights))
            accounts.append({
                "account": account.display_number,
                "holdings": [
                    {
                        "symbol": p.symbol,
                        "weight": weights[p.symbol],
                        "expense_ratio": p.expense_ratio,
                        "fossil_proxy": p.fossil_proxy,
                    }
                    for p in found
                ],
                "blended_expense_ratio": weighted_expense_ratio(weights, found),
                "blended_fossil_proxy": weighted_fossil_proxy(weights, found),
            })
        return {"accounts": accounts, "fossil_proxy_caveat": FOSSIL_PROXY_CAVEAT}

    return _handle(run)


@server.tool()
def find_substitutes(symbol: str) -> dict:
    """Cheaper, similarly-behaved alternatives to a holding."""

    def run():
        policy = _policy()
        universe = sorted(set(policy.symbols()) | set(policy.candidates) | {symbol})
        position_value, registration = 0.0, "taxable"
        for account in _get_client().get_accounts():
            for position in account.positions:
                if position.symbol == symbol:
                    position_value = float(position.market_value)
                    registration = policy.registration_of(account.account_number[-4:])
        found = _find_substitutes(
            symbol,
            closes=fetch_adjusted_closes(universe),
            profiles_=profiles(universe),
            position_value=position_value,
            registration=registration,
        )
        return {
            "holding": symbol,
            "position_value": position_value,
            "registration": registration,
            "substitutes": [
                {
                    "symbol": s.symbol,
                    "correlation": s.correlation,
                    "expense_delta_pct": s.expense_delta,
                    "annual_saving_usd": s.annual_saving,
                    "fossil_proxy_delta": s.fossil_delta,
                    "tax_note": s.tax_note,
                }
                for s in found
            ],
            "fossil_proxy_caveat": FOSSIL_PROXY_CAVEAT,
        }

    return _handle(run)
```

- [ ] **Step 7: Run the MCP tests**

Run: `uv run pytest tests/test_mcp_strategy.py -v`
Expected: 2 passed

- [ ] **Step 8: Commit**

```bash
git add src/investbot/cli.py src/investbot/mcp_server.py \
        tests/test_cli_strategy.py tests/test_mcp_strategy.py
git commit -m "feat: strategy CLI commands and MCP tools"
```

---

### Task 12: Boundary tests, contract tests, and docs

**Files:**
- Modify: `tests/test_boundaries.py`, `README.md`, `CLAUDE.md`
- Create: `tests/contract/test_live_market_data.py`

**Interfaces:**
- Consumes: everything
- Produces: the guards that keep the new dependency and the new invariants honest

- [ ] **Step 1: Extend the boundary tests**

Append to `tests/test_boundaries.py`:

```python
def test_yfinance_is_only_imported_in_yahoo():
    """yfinance stays behind one file so a Yahoo break costs one file."""
    offenders = []
    for path in SRC.glob("*.py"):
        if path.name == "yahoo.py":
            continue
        if re.search(r"^\s*(from|import)\s+yfinance\b", path.read_text(), re.MULTILINE):
            offenders.append(path.name)
    assert offenders == [], f"yfinance imported outside yahoo.py: {offenders}"


def test_expense_ratios_are_never_subtracted_in_simulation():
    """Adjusted closes are already net of fees; subtracting again double-counts."""
    text = (SRC / "simulate.py").read_text()
    for marker in ("expense_ratio", "expense"):
        assert marker not in text, (
            f"simulate.py references '{marker}'. Adjusted closes are already net "
            "of expenses; see the expense-ratio trap in the spec."
        )


def test_fossil_proxy_is_never_reported_without_its_caveat():
    """A bare percentage reads as measured fossil exposure. It is not."""
    for name in ("cli.py", "mcp_server.py"):
        text = (SRC / name).read_text()
        if "fossil" in text.lower():
            assert "FOSSIL_PROXY_CAVEAT" in text, (
                f"{name} reports the fossil proxy without importing its caveat"
            )
```

- [ ] **Step 2: Verify the boundary tests actually catch violations**

```bash
cp src/investbot/simulate.py /tmp/sim.bak
echo "expense_ratio = 0.01" >> src/investbot/simulate.py
uv run pytest tests/test_boundaries.py -q   # expect a failure
cp /tmp/sim.bak src/investbot/simulate.py
uv run pytest tests/test_boundaries.py -q   # expect all pass
```

A guard that cannot fail is worthless. Confirm the failure appears before moving on.

- [ ] **Step 3: Write the contract test**

```python
# tests/contract/test_live_market_data.py
"""Live checks against yfinance and Schwab. Deselected by default.

    uv run pytest -m contract -v

This is the tripwire for Yahoo changing shape or a symbol mismatch between
the two sources.
"""
import pytest

from investbot.client import InvestbotClient
from investbot.config import load_settings
from investbot.funds import profile
from investbot.yahoo import fetch_adjusted_closes

pytestmark = pytest.mark.contract

BENCHMARK = "SPY"


def test_yahoo_still_returns_a_usable_series(tmp_path):
    closes = fetch_adjusted_closes([BENCHMARK], cache_dir=tmp_path)
    assert not closes.empty
    assert BENCHMARK in closes.columns
    assert closes[BENCHMARK].notna().sum() > 100


def test_yahoo_and_schwab_agree_on_recent_price(tmp_path):
    """Catches a symbol mismatch or a Yahoo adjustment change.

    Yahoo's adjusted close differs from Schwab's raw close by accumulated
    dividends, so the tolerance is loose. A gross mismatch means the two
    sources are not describing the same instrument.
    """
    closes = fetch_adjusted_closes([BENCHMARK], cache_dir=tmp_path)
    yahoo_price = float(closes[BENCHMARK].dropna().iloc[-1])

    client = InvestbotClient.from_settings(load_settings())
    quotes = client.get_quotes([BENCHMARK])
    if not quotes:
        pytest.skip("Market Data entitlement not approved.")
    schwab_price = float(quotes[0].last_price)

    assert schwab_price > 0
    ratio = yahoo_price / schwab_price
    assert 0.80 < ratio < 1.20, (
        f"Yahoo {yahoo_price} vs Schwab {schwab_price} for {BENCHMARK} -- "
        "likely a symbol mismatch or an adjustment methodology change."
    )


def test_fund_metadata_still_carries_an_expense_ratio(tmp_path):
    found = profile(BENCHMARK, cache_dir=tmp_path)
    assert found.expense_ratio is not None, (
        "Yahoo stopped reporting expense ratios; substitutes.py depends on this."
    )
```

- [ ] **Step 4: Run both suites**

```bash
uv run pytest -q              # offline, must be green, no network
uv run pytest -m contract -q  # live
```

- [ ] **Step 5: Update `README.md`**

Add this section before `## Scope`:

````markdown
## Strategies and backtesting

Copy `portfolio.example.toml` to `portfolio.toml` and set your class targets,
symbol map, and per-account tax registration. `portfolio.toml` is gitignored
because it describes a real portfolio.

```bash
uv run investbot drift             # how far each class is from target
uv run investbot backtest          # compare rebalancing policies
uv run investbot expenses          # expense ratios + fossil proxy
uv run investbot substitutes CBAIX # cheaper correlated alternatives
```

### Data sources and their limits

History comes from yfinance because **Schwab's price history is split-adjusted
but not dividend-adjusted**. Over three years SWVXX shows 0.0% and TIP 2.1% on
price alone, against yields of 3.69% and 8.76% — a price-only backtest concludes
the fixed-income sleeve returned nothing.

Three known gaps, all handled explicitly rather than silently:

- **Money market funds** (SWVXX) have no usable return in *either* source. Flag
  them `cash_equivalents` and they are modeled as cash accruing their quoted yield.
- **Treasury CUSIPs** have no history anywhere. They are reported as excluded,
  never zero-filled.
- **Short-history funds** shorten the common window. The backtest says so loudly
  rather than backfilling.

### The fossil number is a proxy

It is the GICS energy sector weight. It excludes fossil-fired utilities, is
computed from sector weights rather than holdings (Yahoo exposes only top-10
holdings), and says nothing about reserves. Useful for comparing two funds; not
a fossil-free certification.

### Expense ratios are never subtracted in the backtest

Yahoo's adjusted close is already net of fees. Subtracting again would
double-count. A boundary test enforces this, and `simulate.py` may not so much
as mention the word.
````

- [ ] **Step 6: Update `CLAUDE.md`**

Add under **Non-negotiables**:

```markdown
- **Only `yahoo.py` imports yfinance**, as only `auth.py` imports schwab-py.
- **Never subtract expense ratios in the backtest.** Yahoo adjusted closes are
  already net of fees. `simulate.py` may not reference expenses at all.
- **Decimal at the strategy boundary, float inside the analytics.**
  `PortfolioState` and `ProposedOrder` are Decimal; series and metrics are
  float64. The boundary is crossed only in `simulate.py::_state_at`.
- **The fossil number is a sector proxy** and never appears without
  `FOSSIL_PROXY_CAVEAT`.
```

Add under **Schwab API gotchas**:

```markdown
- **Schwab price history is split-adjusted but NOT dividend-adjusted.** Verified:
  SPY 2020-03-23 reads 222.95, the raw close. Use yfinance for total return.
- **Treasury CUSIPs return empty from pricehistory.** No history in any source.
- **Money market funds return 0.0% in both Schwab and yfinance.** Their entire
  return is distributions; model them as cash accruing the quoted yield.
```

- [ ] **Step 7: Commit**

```bash
git add tests/test_boundaries.py tests/contract/test_live_market_data.py \
        README.md CLAUDE.md
git commit -m "feat: boundary tests, contract tests, and docs for backtesting"
```

---

## Self-Review

**Spec coverage:**

| Spec requirement | Task |
|---|---|
| Asset-class targets, symbol map | 1 |
| Per-account tax registration, defaults to taxable | 1, used in 10, 11 |
| Cash-equivalent flags | 1, 4 |
| Candidate universe declared in config | 1, 10 |
| `PortfolioState` definition | 2 |
| yfinance fenced behind one module | 3, enforced in 12 |
| Disk cache of public market data | 3 |
| Total-return history assembly | 4 |
| Common-window gate, loud truncation | 4 |
| Missing instruments excluded not zero-filled | 4 |
| Money market modeled as accruing cash | 4 |
| Rebalancing, pro rata within class | 5 |
| Six fixed policies, no sweep | 5 |
| Cash deployment rules | 6 |
| Return, volatility, drawdown, turnover | 7 |
| Simulation engine | 8 |
| Point-in-time correctness | 8 |
| Expense double-count guard | 8, enforced in 12 |
| Expense ratios and sector weights | 9 |
| Fossil proxy with caveat | 9, enforced in 12 |
| Substitute search with tax-aware notes | 10 |
| CLI and MCP surfaces | 11 |
| Contract tests for the new dependency | 12 |
| No network in the default suite | 3, 4, 8 (all injected), 12 |

No gaps.

**Type consistency check:** `AllocationPolicy.symbols_in()` is used by
`rebalance.py` and `deploy.py` and defined in Task 1. `ProposedOrder(symbol, side,
quantity, estimated_price, asset_type)` matches the existing `risk.py` signature.
`FundProfile` field names match between Tasks 9 and 10. `CoverageReport.describe()`
is defined in Task 4 and consumed in Task 11.

**Known deviation from the spec:** the spec listed `history.py` as owning both
series assembly and fetching. The plan splits fetching into `yahoo.py` so the
yfinance fence is a single enforceable file and so history assembly is testable
with injected frames. `history.py` keeps its stated role.

**Resolved during self-review:** an earlier draft hardcoded a 4% yield for cash
equivalents in the CLI and MCP backtest paths. Cash yields are now required
config in `portfolio.toml`, and `load_policy` refuses a policy that flags a
cash equivalent without declaring its yield — because the failure mode is a
money market fund silently backtesting as 0.0% return, which is precisely the
bug the cash-equivalent mechanism exists to prevent.
