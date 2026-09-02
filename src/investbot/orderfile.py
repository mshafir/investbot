"""The orders file: named trades, written down before they are placed.

This is the only input that reaches Schwab. `rebalance.propose` produces
bulk proposals from a strategy; this produces exactly what a human read and
approved, in the order they wrote it.

The parser refuses rather than accommodates. Every rejection below is a
mistake that would otherwise have been placed with real money: a misspelled
key silently dropping a limit price, a lowercase side, a float notional
carrying binary rounding into a dollar amount.
"""
import re
import tomllib
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

SIDES = frozenset({"BUY", "SELL"})

_KEYS = frozenset({"symbol", "side", "notional", "limit", "asset_type", "reason", "account"})

_LAST_FOUR = re.compile(r"\d{4}")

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
    #: Last four digits of the account to place in. None means the default
    #: account: `place --account`, or the largest. Never a full number --
    #: this file gets read back into transcripts.
    account: str | None = None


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

    account = table.get("account")
    if account is not None and not (
        isinstance(account, str) and _LAST_FOUR.fullmatch(account)
    ):
        raise ValueError(
            f"{symbol}: account must be a quoted last-4 such as \"1234\", got "
            f"{account!r}. A full account number does not belong in this file."
        )

    limit = table.get("limit")
    return OrderRequest(
        symbol=symbol,
        side=side,
        notional=_money(table["notional"], "notional", symbol),
        limit=None if limit is None else _money(limit, "limit", symbol),
        asset_type=table.get("asset_type", "EQUITY"),
        reason=table.get("reason", ""),
        account=account,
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


# -- clearing settled orders -------------------------------------------------


def _tables(lines: list[str]) -> list[tuple[int, int]]:
    """(start, end) line ranges of each [[order]] table, end exclusive.

    A table runs from its header to the line before the next header or EOF;
    trailing blank lines and comments belong to the NEXT block, so a
    removal leaves the author's notes where they were.
    """
    starts = [i for i, line in enumerate(lines) if line.strip() == "[[order]]"]
    ranges = []
    for n, start in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else len(lines)
        while end > start + 1 and (
            not lines[end - 1].strip() or lines[end - 1].lstrip().startswith("#")
        ):
            end -= 1
        ranges.append((start, end))
    return ranges


def _remove_where(path: Path | str, matches) -> bool:
    path = Path(path)
    lines = path.read_text().splitlines(keepends=True)
    for start, end in _tables(lines):
        block = "".join(lines[start:end])
        try:
            (order,) = parse_orders(block)
        except (ValueError, tomllib.TOMLDecodeError):
            continue
        if matches(order):
            del lines[start:end]
            path.write_text("".join(lines))
            return True
    return False


def remove(path: Path | str, *, symbol: str, side: str, notional: Decimal) -> bool:
    """Delete the first [[order]] table matching all three fields, leaving
    every comment and every other table untouched. False if none matched."""
    return _remove_where(
        path,
        lambda o: (o.symbol, o.side, o.notional) == (symbol, side, notional),
    )


def remove_nearest(
    path: Path | str, *, symbol: str, side: str, at_least: Decimal, within: Decimal
) -> bool:
    """Delete the table a fill came from, by (symbol, side) and a notional
    in [at_least, at_least + within).

    The file's notional is what the author wrote; the fill is that rounded
    DOWN to whole shares. So the table is the one at or above the fill and
    less than one share's price above it.
    """
    return _remove_where(
        path,
        lambda o: (o.symbol, o.side) == (symbol, side)
        and at_least <= o.notional < at_least + within,
    )
