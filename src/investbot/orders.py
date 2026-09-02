"""Turn a ProposedOrder into a PlaceableOrder: whole shares at a limit price.

Marketable limit pricing: buys at the ask, sells at the bid. In normal
conditions this fills like a market order, but it can never execute at an
absurd price if the book is thin or the market gaps.

No wire format here. The connector builds its own from the four fields of
PlaceableOrder (see brokers/schwab/orders.py::to_spec).
"""
from decimal import ROUND_DOWN, Decimal

from .brokers.protocol import PlaceableOrder, TradableQuote
from .risk import ProposedOrder

#: Asset types this subsystem is willing to place. Mutual funds execute at
#: next NAV with no limit price and are deliberately excluded.
PLACEABLE_ASSET_TYPES = frozenset({"EQUITY", "COLLECTIVE_INVESTMENT", "ETF"})

MUTUAL_FUND_TYPES = frozenset({"MUTUAL_FUND"})


def limit_price_for(side: str, quote: TradableQuote) -> Decimal:
    """Marketable limit: cross the spread, but no further."""
    if side == "BUY":
        return quote.ask
    if side == "SELL":
        return quote.bid
    raise ValueError(f"Cannot price an order with side {side!r}.")


def whole_shares(quantity: Decimal) -> int:
    """Round down. Trading less than asked is the conservative direction."""
    return int(quantity.to_integral_value(rounding=ROUND_DOWN))


def is_placeable_asset_type(asset_type: str) -> bool:
    return asset_type in PLACEABLE_ASSET_TYPES


def checked_limit(side: str, quote: TradableQuote, limit: Decimal) -> Decimal:
    """Validate an author-supplied limit against the live book.

    An explicit limit may only IMPROVE on the marketable price, never worsen
    it: paying above the current offer is strictly worse than crossing the
    spread, so a BUY above the ask is a misplaced decimal rather than an
    intention. 542.00 for 54.20 is a 10x overpay that every other guard in
    the pipeline would wave through.
    """
    if side == "BUY" and limit > quote.ask:
        raise ValueError(
            f"{quote.symbol}: limit {limit} is above the ask {quote.ask}. "
            "An explicit limit may only improve on the marketable price; "
            "omit it to buy at the ask."
        )
    if side == "SELL" and limit < quote.bid:
        raise ValueError(
            f"{quote.symbol}: limit {limit} is below the bid {quote.bid}. "
            "An explicit limit may only improve on the marketable price; "
            "omit it to sell at the bid."
        )
    return limit


def build(
    order: ProposedOrder,
    quote: TradableQuote,
    *,
    limit: Decimal | None = None,
) -> PlaceableOrder:
    """Size and price the order, or raise ValueError explaining why not.

    ``limit`` is the optional explicit price from the orders file. Omitted,
    the order is priced marketable. Either way it is sent as a LIMIT order;
    there is no market-order path.
    """
    if not is_placeable_asset_type(order.asset_type):
        raise ValueError(
            f"{order.symbol}: asset type {order.asset_type} is not placeable "
            "by this subsystem."
        )

    shares = whole_shares(order.quantity)
    if shares <= 0:
        raise ValueError(
            f"{order.symbol}: rounds to zero whole shares from {order.quantity}."
        )

    price = (
        checked_limit(order.side, quote, limit)
        if limit is not None
        else limit_price_for(order.side, quote)
    )

    return PlaceableOrder(
        symbol=order.symbol,
        side=order.side,
        shares=shares,
        limit_price=price,
    )
