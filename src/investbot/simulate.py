"""Backtest engine.

Walks history forward one day at a time, building a PortfolioState from that
day and no later, and calls the same strategy functions live execution will
call. Fills execute at that day's close.

Two invariants this file must never break:
  * A decision on date t sees only data at or before t.
  * Fund fees are NEVER applied here -- adjusted closes are already net of them.
"""
import datetime as dt
from dataclasses import dataclass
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
    #: Every fill, including the initial deployment of starting cash.
    traded_notional: float
    #: Rebalancing only. Turnover uses this, because counting the initial
    #: deployment would make buy-and-hold look like it trades.
    rebalance_notional: float
    metrics: dict
    coverage: CoverageReport | None = None


def _state_at(row, holdings: dict, cash: Decimal, day: dt.date) -> PortfolioState:
    """Build the strategy's view of one day.

    This is the ONLY place the float/Decimal boundary is crossed. repr() round
    trips a float exactly, so no precision is invented or lost.
    """
    prices = {symbol: Decimal(repr(float(value))) for symbol, value in row.items()}
    return PortfolioState(as_of=day, holdings=dict(holdings), prices=prices, cash=cash)


def _apply(orders, holdings: dict, cash: Decimal, day: dt.date):
    """Execute orders at the day's close. Sells settle before buys."""
    fills = []
    for order in sorted(orders, key=lambda o: o.side != "SELL"):
        if order.side == "BUY":
            notional = order.quantity * order.estimated_price
            if notional > cash:
                # Never spend money we do not have; scale the order down.
                if cash <= ZERO:
                    continue
                quantity, notional = cash / order.estimated_price, cash
            else:
                quantity = order.quantity
            cash -= notional
            holdings[order.symbol] = holdings.get(order.symbol, ZERO) + quantity
        else:
            quantity = min(order.quantity, holdings.get(order.symbol, ZERO))
            if quantity <= ZERO:
                continue
            cash += quantity * order.estimated_price
            holdings[order.symbol] = holdings.get(order.symbol, ZERO) - quantity
        fills.append(Fill(day, order.symbol, order.side, quantity, order.estimated_price))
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
            cash, new_fills = _apply(rebalance.propose(state, policy), holdings, cash, day)
            fills.extend(new_fills)
            last_rebalance = day
        elif rebalance.should_rebalance(state, policy, trigger, last_rebalance):
            cash, new_fills = _apply(rebalance.propose(state, policy), holdings, cash, day)
            fills.extend(new_fills)
            last_rebalance = day

        equity_points.append(float(_state_at(row, holdings, cash, day).total_value()))

    equity = pd.Series(equity_points, index=history.index, dtype=float)
    traded = float(sum((f.notional for f in fills), ZERO))

    first_day = history.index[0].date()
    rebalanced = float(
        sum((f.notional for f in fills if f.date > first_day), ZERO)
    )

    return SimulationResult(
        label=trigger.label,
        equity=equity,
        fills=tuple(fills),
        traded_notional=traded,
        rebalance_notional=rebalanced,
        metrics=summarize(equity, rebalanced),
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
    return [
        run(history, policy, trigger, initial_cash=initial_cash, coverage=coverage)
        for trigger in (triggers or ALL_TRIGGERS).values()
    ]
