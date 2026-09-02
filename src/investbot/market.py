"""Market-hours and quote-freshness gates. Neutral: they take the models a
connector produces and know nothing about any wire format.

Both fail closed. A missing hours window or an over-age quote means "do not
trade", never "assume it is fine".
"""
import datetime as dt

from .brokers.protocol import MarketHours, TradableQuote
from .errors import MarketClosedError, StaleQuoteError

UTC = dt.timezone.utc

#: How old a quote may be and still price an order.
#:
#: A quote's timestamp is when it last CHANGED, not when we last heard from
#: the market, so a thinly traded fund reads as stale simply for being quiet.
#: At 60s this refused BGRN all afternoon -- sampled at 228s, 249s, 270s and
#: climbing, while quoting a 2.1bp spread, the second tightest held. Nothing
#: was wrong with the book; nobody had traded it in 44 minutes.
#:
#: 600s costs nothing where the guard was doing work (TIP and GLDM never
#: exceeded 5s in the same sample) and the risk it was imagining belongs to
#: market orders, which this system cannot place. Against a LIMIT order a
#: stale quote can only cause a NON-FILL, never a bad fill. max_spread_bp is
#: what actually protects the price.
MAX_QUOTE_AGE = dt.timedelta(seconds=600)


def validate_quote(
    quote: TradableQuote,
    *,
    now: dt.datetime | None = None,
    max_age: dt.timedelta = MAX_QUOTE_AGE,
) -> TradableQuote:
    """Refuse a quote too old to price a marketable limit from.

    Shape problems (a missing side, a crossed book) are the connector's to
    refuse while parsing; this gate is about age, which only the caller's
    clock and the caller's risk limits can judge."""
    now = now or dt.datetime.now(UTC)
    age = now - quote.quote_time
    if age > max_age:
        raise StaleQuoteError(f"{quote.symbol}: quote is {age.total_seconds():.0f}s old.")
    return quote


def assert_market_open(hours: MarketHours | None, now: dt.datetime | None = None) -> None:
    """Raise MarketClosedError unless the regular session is open right now.

    None means the broker reported no session -- a non-trading day, or a
    response it could not read. Both refuse. Extended hours are never used:
    a marketable limit priced now would be stale by the open."""
    now = now or dt.datetime.now(UTC)
    if hours is None:
        raise MarketClosedError("Not a trading day, or no regular session reported; refusing to trade.")
    if not (hours.open <= now <= hours.close):
        raise MarketClosedError(
            f"Outside the regular session ({hours.open.isoformat()} to {hours.close.isoformat()})."
        )
