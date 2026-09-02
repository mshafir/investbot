"""The orders file: named trades, written down before they are placed.

This is the only input that reaches Schwab. `rebalance.propose` produces
bulk proposals from a strategy; this produces exactly what a human read and
approved, in the order they wrote it.

The parser refuses rather than accommodates. Every rejection below is a
mistake that would otherwise have been placed with real money: a misspelled
key silently dropping a limit price, a lowercase side, a float notional
carrying binary rounding into a dollar amount.
"""
import tomllib
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

SIDES = frozenset({"BUY", "SELL"})

_KEYS = frozenset({"symbol", "side", "notional", "limit", "asset_type", "reason"})

ZERO = Decimal("0")


@dataclass(frozen=True)
class OrderRequest:
    """One line of the file. Not yet priced, so not yet a ProposedOrder."""

    symbol: str
    side: str
    #: Dollars to spend or raise. Shares are derived at run time from a live
    #: quote, because a share count written now is stale by the time it runs.
    notional: Decimal
    #: None means price it marketable -- buy at the ask, sell at the bid.
    limit: Decimal | None = None
    asset_type: str = "EQUITY"
    reason: str = ""


def _money(value, field: str, symbol: str) -> Decimal:
    """Parse a money field, refusing anything that arrived as a float.

    TOML has a real float type, so `notional = 322.45` reaches us already
    rounded to binary. Decimal(float) is banned repo-wide for exactly that
    reason, and silently absorbing the error at the one place it becomes
    dollars is worse than making the author add two quotes.
    """
    if isinstance(value, float):
        raise ValueError(
            f"{symbol}: {field} must be a quoted string, not a bare decimal "
            f"({value}). TOML reads it as a float, which cannot represent "
            f"money exactly. Write {field} = \"{value}\"."
        )
    if not isinstance(value, (str, int)):
        raise ValueError(f"{symbol}: {field} must be a quoted string or integer.")
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{symbol}: {field} is not a number ({value!r}).") from None
    if parsed <= ZERO:
        raise ValueError(f"{symbol}: {field} must be positive, got {parsed}.")
    return parsed


def _one(table: dict, index: int) -> OrderRequest:
    symbol = table.get("symbol")
    if not symbol or not isinstance(symbol, str):
        raise ValueError(f"order {index}: symbol is required.")

    # Checked before anything else is trusted: an unknown key means the file
    # does not say what its author thinks it says.
    unknown = sorted(set(table) - _KEYS)
    if unknown:
        raise ValueError(
            f"{symbol}: unknown key(s) {', '.join(unknown)}. "
            f"Known keys: {', '.join(sorted(_KEYS))}."
        )

    side = table.get("side")
    if side not in SIDES:
        raise ValueError(
            f"{symbol}: side must be exactly BUY or SELL, got {side!r}. "
            "Case is not normalised -- a lowercase side is a typo in a file "
            "whose purpose is to be read carefully."
        )

    if "notional" not in table:
        raise ValueError(f"{symbol}: notional is required.")

    limit = table.get("limit")
    return OrderRequest(
        symbol=symbol,
        side=side,
        notional=_money(table["notional"], "notional", symbol),
        limit=None if limit is None else _money(limit, "limit", symbol),
        asset_type=table.get("asset_type", "EQUITY"),
        reason=table.get("reason", ""),
    )


def parse_orders(text: str) -> list[OrderRequest]:
    """Parse orders file contents. Raises ValueError on anything ambiguous."""
    data = tomllib.loads(text)
    if not data:
        return []
    if "order" not in data:
        raise ValueError(
            "no [[order]] tables found. Each order is a [[order]] table; "
            "a file with keys at the top level is missing its header."
        )
    return [_one(t, i) for i, t in enumerate(data["order"], start=1)]


def load_orders(path: Path | str) -> list[OrderRequest]:
    return parse_orders(Path(path).read_text())
