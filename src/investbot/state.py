"""The single input strategies take.

Deliberately free of account identity, broker types, and any clock, so the
same strategy function serves both the simulator and the live client.
"""
import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from .errors import InvestbotError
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
        return self.holdings.get(symbol, ZERO) * self.prices.get(symbol, ZERO)

    def total_value(self) -> Decimal:
        return sum((self.value_of(s) for s in self.holdings), ZERO) + self.cash

    def class_values(self, policy: AllocationPolicy) -> dict[str, Decimal]:
        """Market value per asset class. Unmapped symbols belong to no class."""
        values = {name: ZERO for name in policy.class_names()}
        for symbol in self.holdings:
            class_name = policy.class_of(symbol)
            if class_name is not None:
                values[class_name] += self.value_of(symbol)

        # Settled cash is cash exposure. Leaving it out of the cash class makes
        # every class read underweight and inverts the drift signal.
        cash_class = policy.cash_class()
        if cash_class is not None:
            values[cash_class] += self.cash
        return values

    def after(self, deltas: dict[str, Decimal]) -> "PortfolioState":
        """A new state with holdings moved and cash adjusted to match.

        `deltas` is signed quantity per symbol: negative sells, positive
        buys. Prices are held fixed, so total value is invariant -- a trade
        changes what the portfolio is made of, not what it is worth.

        This is what lets rebalancing be computed against the portfolio a
        harvest actually leaves behind, rather than the one it started from.
        """
        holdings = dict(self.holdings)
        cash = self.cash
        for symbol, delta in deltas.items():
            if delta == ZERO:
                continue
            price = self.prices.get(symbol)
            if price is None:
                raise InvestbotError(
                    f"no price for {symbol}; cannot value the trade"
                )
            held = holdings.get(symbol, ZERO)
            if held + delta < ZERO:
                raise InvestbotError(
                    f"cannot sell more {symbol} than is held: "
                    f"{-delta} against {held}"
                )
            remaining = held + delta
            if remaining == ZERO:
                # A zero holding left in place reads as a tiny position, and
                # rebalancing will try to trade it.
                holdings.pop(symbol, None)
            else:
                holdings[symbol] = remaining
            cash -= delta * price
        return PortfolioState(
            as_of=self.as_of, holdings=holdings,
            prices=dict(self.prices), cash=cash,
        )

    def class_weights(self, policy: AllocationPolicy) -> dict[str, Decimal]:
        """Fraction of total portfolio value in each class."""
        total = self.total_value()
        values = self.class_values(policy)
        if total == ZERO:
            return {name: ZERO for name in values}
        return {name: value / total for name, value in values.items()}


def state_from_account(account: Account, as_of: dt.date) -> PortfolioState:
    """Build a PortfolioState from a live Schwab account.

    Price is derived as marketValue / quantity rather than fetched separately,
    so the state is internally consistent: value always equals quantity times
    price, matching what Schwab reported.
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
