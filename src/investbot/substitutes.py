"""Find cheaper, similarly-behaved alternatives to a holding.

Reports candidates. Never switches anything: fund substitution has tax
consequences in a taxable account that this subsystem does not model.
"""
from dataclasses import dataclass

import pandas as pd

from .funds import FundProfile
from .lookthrough import overlap as _overlap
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
    #: Fraction of holdings shared with the current position. Defaults to
    #: None, meaning UNKNOWN -- never "low". Correlation measures whether two
    #: funds behave alike; overlap measures whether they hold the same
    #: things, which is the question the wash-sale rule actually asks.
    overlap: float | None = None


def _tax_note(registration: str) -> str:
    if registration in TAX_ADVANTAGED:
        return (
            f"free to execute in a {registration} account: "
            "no taxable gain, no wash sale"
        )
    return "tax cost NOT modeled: switching in a taxable account may realize gains"


def find(
    holding: str,
    *,
    closes: pd.DataFrame,
    profiles_: list[FundProfile],
    position_value: float,
    registration: str,
    holdings: dict | None = None,
) -> list[Substitute]:
    """Candidates that correlate with ``holding`` and cost less."""
    by_symbol = {p.symbol: p for p in profiles_}
    current = by_symbol.get(holding)
    if current is None or current.expense_ratio is None:
        return []
    if holding not in closes.columns:
        return []

    holding_returns = closes[holding].pct_change()
    note = _tax_note(registration)
    found: list[Substitute] = []

    for symbol, candidate in by_symbol.items():
        if symbol == holding or candidate.expense_ratio is None:
            continue
        if symbol not in closes.columns:
            continue

        pair = pd.concat([holding_returns, closes[symbol].pct_change()], axis=1).dropna()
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

        # Absent holdings for EITHER side leaves overlap unknown. Defaulting
        # it to zero would present an unmeasured substitution as a safe one.
        overlap_value = None
        if holdings and holding in holdings and symbol in holdings:
            overlap_value = _overlap(holdings[holding], holdings[symbol])

        found.append(
            Substitute(
                symbol=symbol,
                correlation=correlation,
                overlap=overlap_value,
                expense_delta=expense_delta,
                fossil_delta=fossil_delta,
                annual_saving=position_value * abs(expense_delta) / 100.0,
                tax_note=note,
            )
        )

    return sorted(found, key=lambda s: s.annual_saving or 0.0, reverse=True)
