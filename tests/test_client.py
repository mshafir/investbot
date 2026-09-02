import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import pytest

from investbot.client import InvestbotClient
from investbot.errors import TokenExpiredError

FIXTURES = Path(__file__).parent / "fixtures"
UTC = dt.timezone.utc


def load_fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(), parse_float=Decimal)


class FakeSchwabClient:
    def __init__(self, created):
        self.session = "SESSION"
        self.token_metadata = type(
            "TM", (), {"creation_timestamp": int(created.timestamp()),
                       "token_age": lambda self: 0}
        )()


def make_client(monkeypatch, routes, age_days=1, record=None):
    schwab_client = FakeSchwabClient(dt.datetime.now(UTC) - dt.timedelta(days=age_days))

    def fake_get_json(session, path, params=None, **kwargs):
        assert session == "SESSION"
        if record is not None:
            record.append((path, params))
        return routes[path]

    monkeypatch.setattr("investbot.client.get_json", fake_get_json)
    return InvestbotClient(schwab_client)


def test_get_accounts_returns_models(monkeypatch):
    client = make_client(
        monkeypatch, {"/trader/v1/accounts": load_fixture("accounts_with_positions")}
    )
    accounts = client.get_accounts()
    assert accounts
    assert isinstance(accounts[0].balances.liquidation_value, Decimal)


def test_get_accounts_requests_positions_field(monkeypatch):
    record = []
    client = make_client(
        monkeypatch,
        {"/trader/v1/accounts": load_fixture("accounts_with_positions")},
        record=record,
    )
    client.get_accounts()
    assert record[0][1] == {"fields": "positions"}


def test_get_account_refs_returns_models(monkeypatch):
    client = make_client(
        monkeypatch,
        {"/trader/v1/accounts/accountNumbers": load_fixture("account_numbers")},
    )
    assert client.get_account_refs()


def test_get_quotes_parses_fixture(monkeypatch):
    client = make_client(
        monkeypatch, {"/marketdata/v1/quotes": load_fixture("quotes")}
    )
    assert client.get_quotes(["ZAA", "ZAB"])


def test_get_quotes_with_empty_symbol_list_skips_the_call(monkeypatch):
    record = []
    client = make_client(monkeypatch, {}, record=record)
    assert client.get_quotes([]) == []
    assert record == []


def test_get_quotes_deduplicates_and_sorts_symbols(monkeypatch):
    record = []
    client = make_client(
        monkeypatch, {"/marketdata/v1/quotes": {}}, record=record
    )
    client.get_quotes(["B", "A", "B"])
    assert record[0][1] == {"symbols": "A,B"}


def test_expired_token_aborts_before_any_request(monkeypatch):
    record = []
    client = make_client(monkeypatch, {"/trader/v1/accounts": []}, age_days=8, record=record)
    with pytest.raises(TokenExpiredError):
        client.get_accounts()
    assert record == []


def test_orders_supply_required_date_range(monkeypatch):
    """Schwab returns 400 without fromEnteredTime/toEnteredTime."""
    record = []
    client = make_client(
        monkeypatch, {"/trader/v1/accounts/HASH/orders": []}, record=record
    )
    client.get_orders("HASH")
    params = record[0][1]
    assert "fromEnteredTime" in params and "toEnteredTime" in params


def test_transactions_supply_required_date_range(monkeypatch):
    record = []
    client = make_client(
        monkeypatch, {"/trader/v1/accounts/HASH/transactions": []}, record=record
    )
    client.get_transactions("HASH")
    params = record[0][1]
    assert "startDate" in params and "endDate" in params and "types" in params


def test_date_range_stays_within_schwab_60_day_limit(monkeypatch):
    record = []
    client = make_client(
        monkeypatch, {"/trader/v1/accounts/HASH/orders": []}, record=record
    )
    client.get_orders("HASH")
    start = dt.datetime.strptime(
        record[0][1]["fromEnteredTime"], "%Y-%m-%dT%H:%M:%SZ"
    ).replace(tzinfo=UTC)
    age = dt.datetime.now(UTC) - start
    assert age < dt.timedelta(days=60)


def test_orders_are_redacted(monkeypatch):
    client = make_client(
        monkeypatch,
        {"/trader/v1/accounts/HASH/orders": [{"accountNumber": "123456789"}]},
    )
    assert client.get_orders("HASH")[0]["accountNumber"] == "****6789"


def test_transactions_are_redacted(monkeypatch):
    client = make_client(
        monkeypatch,
        {"/trader/v1/accounts/HASH/transactions": [{"accountNumber": "987654321"}]},
    )
    assert client.get_transactions("HASH")[0]["accountNumber"] == "****4321"
