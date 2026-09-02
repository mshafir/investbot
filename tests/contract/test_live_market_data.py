"""Live checks against yfinance and Schwab. Deselected by default.

    uv run pytest -m contract -v

This is the tripwire for Yahoo changing shape or a symbol mismatch between
the two sources.
"""
import pytest

from investbot.brokers.schwab import SchwabBroker
from investbot.config import load_settings
from investbot.errors import AuthError
from investbot.funds import profile
from investbot.yahoo import fetch_adjusted_closes

pytestmark = pytest.mark.contract

BENCHMARK = "SPY"


def test_yahoo_still_returns_a_usable_series(tmp_path):
    closes = fetch_adjusted_closes([BENCHMARK], cache_dir=tmp_path)
    assert not closes.empty
    assert BENCHMARK in closes.columns
    assert closes[BENCHMARK].notna().sum() > 100


def test_yahoo_download_still_returns_a_multiindex(tmp_path):
    """The adapter flattens (Price, Ticker); a shape change breaks parsing."""
    import yfinance as yf

    frame = yf.download([BENCHMARK], period="5d", auto_adjust=True,
                        progress=False, actions=False)
    assert not frame.empty
    assert "Close" in (
        frame.columns.get_level_values(0) if hasattr(frame.columns, "levels")
        else frame.columns
    )


def test_yahoo_and_schwab_agree_on_recent_price(tmp_path):
    """Catches a symbol mismatch or an adjustment-methodology change.

    Yahoo's adjusted close differs from Schwab's raw close by accumulated
    dividends, so the tolerance is loose. A gross mismatch means the two
    sources are not describing the same instrument.
    """
    closes = fetch_adjusted_closes([BENCHMARK], cache_dir=tmp_path)
    yahoo_price = float(closes[BENCHMARK].dropna().iloc[-1])

    broker = SchwabBroker.from_settings(load_settings())
    try:
        quotes = broker.quotes([BENCHMARK])
    except AuthError:
        pytest.skip("Market Data entitlement not approved.")
    if BENCHMARK not in quotes:
        pytest.skip("No quote returned.")

    schwab_price = float(quotes[BENCHMARK].mid)
    assert schwab_price > 0
    ratio = yahoo_price / schwab_price
    assert 0.80 < ratio < 1.20, (
        f"Yahoo {yahoo_price} vs Schwab {schwab_price} for {BENCHMARK} -- "
        "likely a symbol mismatch or an adjustment methodology change."
    )


def test_fund_metadata_still_carries_an_expense_ratio(tmp_path):
    found = profile(BENCHMARK, cache_dir=tmp_path)
    assert found.expense_ratio is not None, (
        "Yahoo stopped reporting expense ratios; substitutes.py depends on this."
    )


def test_schwab_price_history_is_still_not_dividend_adjusted(tmp_path):
    """The finding this entire subsystem is built on.

    If Schwab ever starts adjusting for dividends, yfinance becomes optional.
    Until then, a price-only backtest is wrong for the bond sleeve.
    """
    import datetime as dt

    from investbot.brokers.schwab.auth import load_client, session_of
    from investbot.brokers.schwab.transport import get_json

    session = session_of(load_client(load_settings()))
    end = dt.datetime.now(dt.timezone.utc)
    start = end - dt.timedelta(days=365 * 3)
    payload = get_json(session, "/marketdata/v1/pricehistory", {
        "symbol": "TIP", "periodType": "year", "frequencyType": "daily",
        "frequency": 1,
        "startDate": int(start.timestamp() * 1000),
        "endDate": int(end.timestamp() * 1000),
    })
    candles = payload.get("candles", [])
    if len(candles) < 100:
        pytest.skip("Insufficient Schwab history returned.")

    schwab_return = float(candles[-1]["close"]) / float(candles[0]["close"]) - 1
    yahoo = fetch_adjusted_closes(["TIP"], cache_dir=tmp_path)["TIP"].dropna()
    yahoo_recent = yahoo[yahoo.index >= yahoo.index[-1] - pd_offset()]
    yahoo_return = float(yahoo_recent.iloc[-1] / yahoo_recent.iloc[0]) - 1

    assert yahoo_return > schwab_return + 0.05, (
        f"TIP: Schwab price-only {schwab_return:.1%} vs Yahoo total {yahoo_return:.1%}. "
        "If these now agree, Schwab may have started adjusting for dividends."
    )


def pd_offset():
    import pandas as pd

    return pd.Timedelta(days=365 * 3)
