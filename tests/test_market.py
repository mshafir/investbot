import datetime as dt
from decimal import Decimal

import pytest

from investbot.errors import MarketClosedError, StaleQuoteError
from investbot.market import assert_market_open, tradable_quote

EASTERN = dt.timezone(dt.timedelta(hours=-4))


def hours(is_open=True, day="2026-08-21"):
    return {"equity": {"EQ": {
        "date": day, "isOpen": is_open,
        "sessionHours": {
            "preMarket": [{"start": f"{day}T07:00:00-04:00", "end": f"{day}T09:30:00-04:00"}],
            "regularMarket": [{"start": f"{day}T09:30:00-04:00", "end": f"{day}T16:00:00-04:00"}],
        },
    }}}


def at(hour, minute=0):
    return dt.datetime(2026, 8, 21, hour, minute, tzinfo=EASTERN)


def test_open_during_the_regular_session():
    assert_market_open(hours(), now=at(11))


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


def test_holiday_is_closed_even_inside_normal_session_hours():
    with pytest.raises(MarketClosedError):
        assert_market_open(hours(is_open=False), now=at(11))


def test_missing_session_data_is_treated_as_closed():
    """Fail closed: never assume the market is open."""
    with pytest.raises(MarketClosedError):
        assert_market_open({"equity": {"EQ": {"isOpen": True}}}, now=at(11))


def test_malformed_payload_is_treated_as_closed():
    with pytest.raises(MarketClosedError):
        assert_market_open({}, now=at(11))


NOW = dt.datetime(2026, 8, 21, 15, 0, tzinfo=dt.timezone.utc)


def quote_entry(bid="100.00", ask="100.10", age_seconds=1):
    ts = int((NOW - dt.timedelta(seconds=age_seconds)).timestamp() * 1000)
    return {"quote": {"bidPrice": Decimal(bid), "askPrice": Decimal(ask), "quoteTime": ts}}


def test_fresh_quote_is_tradable():
    quote = tradable_quote("VTI", quote_entry(), now=NOW)
    assert quote.bid == Decimal("100.00") and quote.ask == Decimal("100.10")


def test_spread_is_computed_in_basis_points():
    """100.00/100.10 -> 0.10 over a 100.05 mid -> ~9.995 bp."""
    assert tradable_quote("VTI", quote_entry(), now=NOW).spread_bp == pytest.approx(
        Decimal("9.995"), abs=Decimal("0.01"))


def test_mid_is_the_average_of_bid_and_ask():
    assert tradable_quote("VTI", quote_entry(), now=NOW).mid == Decimal("100.05")


def test_quote_older_than_the_age_limit_is_refused():
    with pytest.raises(StaleQuoteError):
        tradable_quote("VTI", quote_entry(age_seconds=601), now=NOW)


def test_quote_at_exactly_the_age_limit_is_accepted():
    assert tradable_quote("VTI", quote_entry(age_seconds=600), now=NOW)


def test_a_quiet_book_is_not_a_stale_one():
    """Raised 60s -> 600s on 2026-09-02, measured against the live feed.

    `quoteTime` is when the quote last CHANGED, not when we last heard from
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
    assert tradable_quote("VTI", quote_entry(age_seconds=270), now=NOW)


def test_missing_bid_is_refused():
    entry = quote_entry()
    del entry["quote"]["bidPrice"]
    with pytest.raises(StaleQuoteError):
        tradable_quote("VTI", entry, now=NOW)


def test_zero_ask_is_refused():
    with pytest.raises(StaleQuoteError):
        tradable_quote("VTI", quote_entry(ask="0"), now=NOW)


def test_crossed_market_is_refused():
    """bid above ask means the book is broken; never trade into it."""
    with pytest.raises(StaleQuoteError):
        tradable_quote("VTI", quote_entry(bid="101.00", ask="100.00"), now=NOW)


def test_mutual_fund_entry_with_no_quote_time_is_refused():
    with pytest.raises(StaleQuoteError):
        tradable_quote("CBAIX", {"quote": {"bidPrice": Decimal("0"),
                                           "askPrice": Decimal("0")}}, now=NOW)
