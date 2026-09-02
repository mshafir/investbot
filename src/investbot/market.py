"""Market-hours and quote-freshness gates.

Both fail closed. A missing or malformed response means "do not trade", never
"assume it is fine".
"""
import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from .errors import MarketClosedError, StaleQuoteError

UTC = dt.timezone.utc

#: How old a quote may be and still price an order.
#:
#: `quoteTime` is when the quote last CHANGED, not when we last heard from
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

MARKET_HOURS_PATH = "/marketdata/v1/markets"


@dataclass(frozen=True)
class TradableQuote:
    symbol: str
    bid: Decimal
    ask: Decimal
    quote_time: dt.datetime

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / Decimal("2")

    @property
    def spread_bp(self) -> Decimal:
        return (self.ask - self.bid) / self.mid * Decimal("10000")


def regular_session(payload) -> tuple[dt.datetime, dt.datetime] | None:
    """The regular-session window, or None if the payload does not carry one."""
    try:
        window = payload["equity"]["EQ"]["sessionHours"]["regularMarket"][0]
        return (
            dt.datetime.fromisoformat(window["start"]),
            dt.datetime.fromisoformat(window["end"]),
        )
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def assert_market_open(payload, now: dt.datetime | None = None) -> None:
    """Raise MarketClosedError unless the regular session is open right now.

    ``isOpen`` alone is not enough: it means today is a trading day, not that
    the market is open at this moment.
    """
    now = now or dt.datetime.now(UTC)

    try:
        is_trading_day = bool(payload["equity"]["EQ"]["isOpen"])
    except (KeyError, TypeError):
        raise MarketClosedError("Market hours unavailable; refusing to trade.")

    if not is_trading_day:
        raise MarketClosedError("Not a trading day.")

    window = regular_session(payload)
    if window is None:
        raise MarketClosedError(
            "Market hours response carried no regular session; refusing to trade."
        )

    start, end = window
    if not (start <= now <= end):
        raise MarketClosedError(
            f"Outside the regular session ({start.isoformat()} to {end.isoformat()})."
        )


def tradable_quote(
    symbol: str,
    entry: dict,
    now: dt.datetime | None = None,
    max_age: dt.timedelta = MAX_QUOTE_AGE,
) -> TradableQuote:
    """Validate a quote entry for marketable-limit pricing, or refuse."""
    now = now or dt.datetime.now(UTC)
    quote = (entry or {}).get("quote") or {}

    raw_time = quote.get("quoteTime")
    if raw_time is None:
        raise StaleQuoteError(f"{symbol}: quote carries no timestamp.")
    # quoteTime is epoch milliseconds.
    quote_time = dt.datetime.fromtimestamp(int(raw_time) / 1000, tz=UTC)

    age = now - quote_time
    if age > max_age:
        raise StaleQuoteError(f"{symbol}: quote is {age.total_seconds():.0f}s old.")

    bid, ask = quote.get("bidPrice"), quote.get("askPrice")
    if bid is None or ask is None:
        raise StaleQuoteError(f"{symbol}: quote is missing a bid or ask.")

    bid, ask = Decimal(str(bid)), Decimal(str(ask))
    if bid <= 0 or ask <= 0:
        raise StaleQuoteError(f"{symbol}: non-positive bid or ask ({bid}/{ask}).")
    if bid > ask:
        raise StaleQuoteError(f"{symbol}: crossed market, bid {bid} above ask {ask}.")

    return TradableQuote(symbol=symbol, bid=bid, ask=ask, quote_time=quote_time)
