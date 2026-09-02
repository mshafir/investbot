"""Live read-only calls against the real Schwab API.

Deselected by default. Run deliberately:

    uv run pytest -m contract -v

This is the tripwire for Schwab API drift and for schwab-py going stale.
It only reads; it never places an order.
"""
import pytest

import datetime as dt

from investbot.brokers.schwab import SchwabBroker
from investbot.config import load_settings
from investbot.errors import AuthError

pytestmark = pytest.mark.contract


@pytest.fixture(scope="module")
def client():
    return SchwabBroker.from_settings(load_settings())


SINCE = dt.date.today() - dt.timedelta(days=59)


def test_token_is_still_valid(client):
    status = client.token_status()
    assert not status.is_expired, "Run `investbot auth --manual` before contract tests."


def test_account_refs_parse(client):
    refs = client.account_refs()
    assert refs, "No linked accounts returned."
    assert all(ref.hash_value for ref in refs)


def test_accounts_and_positions_still_parse(client):
    """Fails if Schwab renamed a field our models depend on."""
    accounts = client.accounts()
    assert accounts
    for account in accounts:
        assert account.balances.liquidation_value is not None
        for position in account.positions:
            assert position.symbol
            assert position.instrument.asset_type


def test_orders_endpoint_accepts_our_date_range(client):
    """Regression: this endpoint 400s when the date range is omitted."""
    ref = client.account_refs()[0]
    assert isinstance(client.orders(ref, since=SINCE), list)


def test_transactions_endpoint_accepts_our_date_range(client):
    ref = client.account_refs()[0]
    assert isinstance(client.transactions(ref, since=SINCE), list)


def test_quotes_still_parse(client):
    """Skips cleanly if the app lacks the Market Data entitlement."""
    accounts = client.accounts()
    symbols = [p.symbol for a in accounts for p in a.positions][:5]
    if not symbols:
        pytest.skip("No positions to quote.")
    try:
        quotes = client.quotes(symbols)
    except AuthError:
        pytest.skip("Market Data entitlement not approved for this app.")
    assert quotes, "no tradable quote parsed for any held symbol"
