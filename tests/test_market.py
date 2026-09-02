import datetime as dt
from decimal import Decimal

import pytest

from investbot.brokers.protocol import MarketHours, TradableQuote
from investbot.errors import MarketClosedError, StaleQuoteError
from investbot.market import assert_market_open, validate_quote

EASTERN = dt.timezone(dt.timedelta(hours=-4))


def hours(day="2026-08-21"):
    return MarketHours(
        dt.datetime.fromisoformat(f"{day}T09:30:00-04:00"),
        dt.datetime.fromisoformat(f"{day}T16:00:00-04:00"),
    )


def at(hour, minute=0):
    return dt.datetime(2026, 8, 21, hour, minute, tzinfo=EASTERN)


def test_open_during_the_regular_session():
    assert_market_open(hours(), now=at(11))


def test_open_at_the_boundaries():
    assert_market_open(hours(), now=at(9, 30))
    assert_market_open(hours(), now=at(16, 0))


def test_closed_before_the_open():
    with pytest.raises(MarketClosedError):
        assert_market_open(hours(), now=at(9, 0))


def test_premarket_is_not_open():
    """Extended hours are never used: the limit price would be stale by open."""
    with pytest.raises(MarketClosedError):
        assert_market_open(hours(), now=at(8, 30))


def test_closed_after_the_close():
    with pytest.raises(MarketClosedError):
        assert_market_open(hours(), now=at(16, 30))


def test_a_non_trading_day_is_closed_even_inside_normal_session_hours():
    """The connector returns None for a holiday. Fail closed: never assume
    the market is open."""
    with pytest.raises(MarketClosedError, match="trading day"):
        assert_market_open(None, now=at(11))


NOW = dt.datetime(2026, 8, 21, 15, 0, tzinfo=dt.timezone.utc)


def quote(bid="100.00", ask="100.10", age_seconds=1):
    return TradableQuote("VTI", Decimal(bid), Decimal(ask),
                         NOW - dt.timedelta(seconds=age_seconds))


def test_fresh_quote_is_tradable():
    q = validate_quote(quote(), now=NOW)
    assert q.bid == Decimal("100.00") and q.ask == Decimal("100.10")


def test_spread_is_computed_in_basis_points():
    """100.00/100.10 -> 0.10 over a 100.05 mid -> ~9.995 bp."""
    assert validate_quote(quote(), now=NOW).spread_bp == pytest.approx(
        Decimal("9.995"), abs=Decimal("0.01"))


def test_mid_is_the_average_of_bid_and_ask():
    assert validate_quote(quote(), now=NOW).mid == Decimal("100.05")


def test_quote_older_than_the_age_limit_is_refused():
    with pytest.raises(StaleQuoteError, match="old"):
        validate_quote(quote(age_seconds=601), now=NOW)


def test_quote_at_exactly_the_age_limit_is_accepted():
    assert validate_quote(quote(age_seconds=600), now=NOW)


def test_the_age_limit_is_overridable():
    """risk.toml's max_quote_age_s tightens the default."""
    with pytest.raises(StaleQuoteError):
        validate_quote(quote(age_seconds=120), now=NOW, max_age=dt.timedelta(seconds=60))


def test_a_quiet_book_is_not_a_stale_one():
    """Raised 60s -> 600s on 2026-09-02, measured against the live feed.

    A quote's timestamp is when it last CHANGED, not when we last heard from
    the market. BGRN sampled at 228s, 249s, 270s and climbing while showing
    a 2.1bp spread -- the second tightest in the portfolio. Nobody had traded
    a green-bond ETF in 44 minutes; the book was fine. At 60s the guard read
    a quiet market as a broken feed and refused the order.

    Raising it costs nothing where it was doing work: TIP and GLDM never
    exceeded 5s in the same sample. And the exposure it imagined belongs to
    market orders, which this system cannot place -- against a LIMIT order a
    stale quote can only cause a non-fill, never a bad fill. The 25bp spread
    guard is what actually protects the price.
    """
    assert validate_quote(quote(age_seconds=270), now=NOW)
