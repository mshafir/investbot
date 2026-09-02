"""Live previewOrder against the real account. Deselected by default.

    uv run pytest -m contract -v

previewOrder validates an order without executing it, which makes it the only
way to exercise the real order path safely. This is the tripwire for Schwab
changing the order schema.

This file never posts to the live order endpoint.
"""
import datetime as dt
from decimal import Decimal

import pytest

from investbot.brokers.schwab.auth import load_client, session_of
from investbot.client import InvestbotClient
from investbot.config import load_settings
from investbot.errors import OrderRejectedError
from investbot.execute import PREVIEW_PATH, post_once
from investbot.market import MARKET_HOURS_PATH, regular_session, tradable_quote
from investbot.orders import build
from investbot.risk import ProposedOrder
from investbot.brokers.schwab.transport import get_json

pytestmark = pytest.mark.contract

LIQUID = "SPY"


@pytest.fixture(scope="module")
def session():
    return session_of(load_client(load_settings()))


@pytest.fixture(scope="module")
def account_hash():
    return InvestbotClient.from_settings(load_settings()).get_account_refs()[0].hash_value


def test_preview_accepts_our_order_shape(session, account_hash):
    """Fails if Schwab changed the order schema under us."""
    quotes = get_json(session, "/marketdata/v1/quotes", {"symbols": LIQUID})
    entry = quotes.get(LIQUID)
    if entry is None:
        pytest.skip("No quote available.")

    try:
        quote = tradable_quote(LIQUID, entry)
    except Exception:
        pytest.skip("Market closed or quote stale; preview needs a live quote.")

    placeable = build(
        ProposedOrder(symbol=LIQUID, side="BUY", quantity=Decimal("1"),
                      estimated_price=quote.ask, asset_type="EQUITY"),
        quote,
    )

    # previewOrder validates without executing. This places nothing.
    response = post_once(session, PREVIEW_PATH.format(account_hash), placeable.spec)
    assert response.status_code in (200, 201)


def test_preview_rejects_a_malformed_order(session, account_hash):
    """Confirms rejections surface as OrderRejectedError, not as success."""
    with pytest.raises(OrderRejectedError):
        post_once(session, PREVIEW_PATH.format(account_hash),
                  {"orderStrategyType": "SINGLE"})


def test_market_hours_endpoint_still_has_the_expected_shape(session):
    payload = get_json(session, MARKET_HOURS_PATH, {"markets": "equity"})
    assert "equity" in payload
    assert "isOpen" in payload["equity"]["EQ"]
    # regular_session returns None on a shape change, which would silently
    # make assert_market_open refuse everything.
    if payload["equity"]["EQ"]["isOpen"]:
        assert regular_session(payload) is not None


def test_quote_time_is_still_epoch_milliseconds(session):
    """If this became seconds, every quote would read as decades stale."""
    quotes = get_json(session, "/marketdata/v1/quotes", {"symbols": LIQUID})
    raw = quotes[LIQUID]["quote"]["quoteTime"]
    parsed = dt.datetime.fromtimestamp(int(raw) / 1000, tz=dt.timezone.utc)
    assert abs((dt.datetime.now(dt.timezone.utc) - parsed).days) < 7
