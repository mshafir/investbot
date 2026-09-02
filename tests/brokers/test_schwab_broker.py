"""SchwabBroker: the reference connector, driven through a fake session."""
import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import pytest

from investbot.brokers.protocol import Broker, OrderRecord, Trade, TradableQuote
from investbot.brokers.schwab import SchwabBroker
from investbot.errors import TokenExpiredError
from investbot.models import AccountRef

FIXTURES = Path(__file__).parent.parent / "fixtures"
UTC = dt.timezone.utc
REF = AccountRef(accountNumber="123456789", hashValue="HASH")


def load_fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(), parse_float=Decimal)


class FakeSchwabClient:
    def __init__(self, created):
        self.session = "SESSION"
        self.token_metadata = type(
            "TM", (), {"creation_timestamp": int(created.timestamp()),
                       "token_age": lambda self: 0}
        )()


def make_broker(monkeypatch, routes, age_days=1, record=None):
    schwab_client = FakeSchwabClient(dt.datetime.now(UTC) - dt.timedelta(days=age_days))

    def fake_get_json(session, path, params=None, **kwargs):
        assert session == "SESSION"
        if record is not None:
            record.append((path, params))
        return routes[path]

    monkeypatch.setattr("investbot.brokers.schwab.get_json", fake_get_json)
    return SchwabBroker(schwab_client, session="SESSION")


def test_satisfies_the_protocol(monkeypatch):
    assert isinstance(make_broker(monkeypatch, {}), Broker)


def test_accounts_returns_models_and_requests_positions(monkeypatch):
    record = []
    broker = make_broker(
        monkeypatch, {"/trader/v1/accounts": load_fixture("accounts_with_positions")},
        record=record,
    )
    accounts = broker.accounts()
    assert accounts and isinstance(accounts[0].balances.liquidation_value, Decimal)
    assert record[0][1] == {"fields": "positions"}


def test_account_refs_returns_models(monkeypatch):
    broker = make_broker(
        monkeypatch, {"/trader/v1/accounts/accountNumbers": load_fixture("account_numbers")},
    )
    assert broker.account_refs()


def test_quotes_are_keyed_by_symbol_as_tradable_quotes(monkeypatch):
    now_ms = int(dt.datetime.now(UTC).timestamp() * 1000)
    payload = {
        "VTI": {"quote": {"quoteTime": now_ms, "bidPrice": "100.00", "askPrice": "100.10"}},
        "errors": {"invalidSymbols": ["NOPE"]},
    }
    broker = make_broker(monkeypatch, {"/marketdata/v1/quotes": payload})
    quotes = broker.quotes(["VTI", "NOPE"])
    assert set(quotes) == {"VTI"}
    assert quotes["VTI"] == TradableQuote("VTI", Decimal("100.00"), Decimal("100.10"),
                                          quotes["VTI"].quote_time)


def test_quotes_skip_an_unquotable_symbol_and_a_malformed_entry(monkeypatch):
    """Schwab reports unquotable symbols under `errors` rather than failing;
    a malformed entry is "no quote", which the caller refuses upstream."""
    payload = {"CBAIX": {"quote": {"bidPrice": "0", "askPrice": "0"}}}
    broker = make_broker(monkeypatch, {"/marketdata/v1/quotes": payload})
    assert broker.quotes(["CBAIX", "GONE"]) == {}


def test_quotes_with_empty_symbol_list_skip_the_call(monkeypatch):
    record = []
    assert make_broker(monkeypatch, {}, record=record).quotes([]) == {}
    assert record == []


def test_quotes_deduplicate_and_sort_symbols(monkeypatch):
    record = []
    make_broker(monkeypatch, {"/marketdata/v1/quotes": {}}, record=record).quotes(["B", "A", "B"])
    assert record[0][1] == {"symbols": "A,B"}


def test_market_hours_ask_for_the_day_and_parse_the_regular_window(monkeypatch):
    record = []
    payload = {"equity": {"EQ": {"isOpen": True, "sessionHours": {"regularMarket": [
        {"start": "2026-09-02T09:30:00-04:00", "end": "2026-09-02T16:00:00-04:00"}]}}}}
    broker = make_broker(monkeypatch, {"/marketdata/v1/markets": payload}, record=record)
    hours = broker.market_hours(dt.date(2026, 9, 2))
    assert hours is not None and hours.open < hours.close
    assert record[0][1] == {"markets": "equity", "date": "2026-09-02"}


def test_every_read_checks_token_freshness_first(monkeypatch):
    """An expired token must never produce a half-completed operation."""
    record = []
    broker = make_broker(monkeypatch, {"/trader/v1/accounts": []}, age_days=8, record=record)
    with pytest.raises(TokenExpiredError):
        broker.accounts()
    assert record == []


def test_orders_supply_the_required_date_range_and_return_records(monkeypatch):
    """Schwab returns 400 without fromEnteredTime/toEnteredTime."""
    record = []
    payload = [{"orderId": 5, "status": "WORKING", "enteredTime": "2026-09-02T14:00:00+0000",
                "orderLegCollection": [{"instruction": "BUY", "quantity": 3,
                                        "instrument": {"symbol": "TIP"}}]}]
    broker = make_broker(monkeypatch, {"/trader/v1/accounts/HASH/orders": payload},
                         record=record)
    (rec,) = broker.orders(REF, since=dt.date(2026, 9, 2))
    assert rec == OrderRecord(5, "TIP", "BUY", Decimal("3"), "WORKING", dt.date(2026, 9, 2))
    params = record[0][1]
    assert "fromEnteredTime" in params and "toEnteredTime" in params


def test_transactions_supply_the_required_date_range_and_return_trades(monkeypatch):
    record = []
    broker = make_broker(
        monkeypatch, {"/trader/v1/accounts/HASH/transactions": load_fixture("transactions")},
        record=record,
    )
    trades = broker.transactions(REF, since=dt.date(2026, 1, 1))
    assert trades and all(isinstance(t, Trade) for t in trades)
    params = record[0][1]
    assert "startDate" in params and "endDate" in params and params["types"] == "TRADE"


def test_date_range_stays_within_schwab_60_day_limit(monkeypatch):
    """Asking for a year of orders is clamped to what Schwab will answer."""
    record = []
    broker = make_broker(monkeypatch, {"/trader/v1/accounts/HASH/orders": []}, record=record)
    broker.orders(REF, since=dt.date(2020, 1, 1))
    start = dt.datetime.strptime(
        record[0][1]["fromEnteredTime"], "%Y-%m-%dT%H:%M:%SZ"
    ).replace(tzinfo=UTC)
    assert dt.datetime.now(UTC) - start < dt.timedelta(days=60)


def test_a_recent_since_narrows_the_range(monkeypatch):
    record = []
    broker = make_broker(monkeypatch, {"/trader/v1/accounts/HASH/orders": []}, record=record)
    today = dt.datetime.now(UTC).date()
    broker.orders(REF, since=today)
    assert record[0][1]["fromEnteredTime"].startswith(today.isoformat())


def test_the_session_is_the_client_session_by_default(monkeypatch):
    client = FakeSchwabClient(dt.datetime.now(UTC))
    assert SchwabBroker(client)._session == "SESSION"
