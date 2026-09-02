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
        """Stable identifier, used as a dict key and in reports.

        Decimal formatting needs care: ``:g`` leaves "5.00" intact, and
        ``.normalize()`` turns 10 into "1E+1".
        """
        if self.kind != "band":
            return self.kind
        pct = self.band * 100
        whole = pct == pct.to_integral_value()
        return f"band_{int(pct) if whole else pct.normalize()}"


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
    cash_class = policy.cash_class()
    orders: list[ProposedOrder] = []

    for class_name, current_value in class_values.items():
        delta = total * policy.target_of(class_name) - current_value
        if delta == ZERO:
            continue

        if class_name == cash_class and delta < ZERO:
            # Settled cash already falls when the other buys spend it, so only
            # the part the cash balance cannot cover needs an actual sale.
            delta = min(delta + state.cash, ZERO)
            if delta == ZERO:
                continue

        # Tradable members only: hold_only symbols count toward the class
        # weight but can never receive a trade, so allocating to them
        # would silently shrink the sleeve's actual rebalance.
        members = policy.tradable_symbols_in(class_name)
        held = {s: state.value_of(s) for s in members if state.value_of(s) > ZERO}

        # The denominator is TRADABLE value, not class value. Using class
        # value would shrink every trade by the hold_only share of the sleeve.
        tradable_value = sum(held.values(), ZERO)
        if held and tradable_value > ZERO:
            # Pro rata to existing weights, so rebalancing never silently
            # changes which fund expresses a sleeve.
            allocations = {s: delta * (v / tradable_value) for s, v in held.items()}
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
