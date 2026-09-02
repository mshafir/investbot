"""Pure portfolio math. No I/O, no network, no state.

Allocation is by symbol and asset type only. Schwab positions carry
assetType but not sector, so sector allocation is out of scope for v1.
"""
from collections import defaultdict
from decimal import Decimal

from .models import Account, Position

ZERO = Decimal("0")


def total_market_value(positions: list[Position]) -> Decimal:
    return sum((p.market_value for p in positions), ZERO)


def _fractions(totals: dict[str, Decimal]) -> dict[str, Decimal]:
    grand_total = sum(totals.values(), ZERO)
    if grand_total == ZERO:
        return {key: ZERO for key in totals}
    return {key: value / grand_total for key, value in totals.items()}


def allocation_by_symbol(positions: list[Position]) -> dict[str, Decimal]:
    """Fraction of total market value held in each symbol."""
    totals: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for position in positions:
        totals[position.symbol] += position.market_value
    return _fractions(dict(totals))


def allocation_by_asset_type(positions: list[Position]) -> dict[str, Decimal]:
    """Fraction of total market value held in each Schwab asset type."""
    totals: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for position in positions:
        totals[position.instrument.asset_type] += position.market_value
    return _fractions(dict(totals))


def concentration(positions: list[Position], top_n: int = 5) -> Decimal:
    """Share of the portfolio held in its ``top_n`` largest positions."""
    total = total_market_value(positions)
    if total == ZERO:
        return ZERO
    largest = sorted((p.market_value for p in positions), reverse=True)[:top_n]
    return sum(largest, ZERO) / total


def largest_movers(positions: list[Position], limit: int = 5) -> list[Position]:
    """Positions with the biggest absolute move today, largest first."""
    return sorted(
        positions, key=lambda p: abs(p.current_day_profit_loss), reverse=True
    )[:limit]


def cash_drag(account: Account) -> Decimal:
    """Fraction of account value sitting in cash."""
    liquidation_value = account.balances.liquidation_value
    if liquidation_value == ZERO:
        return ZERO
    return account.balances.cash_balance / liquidation_value
