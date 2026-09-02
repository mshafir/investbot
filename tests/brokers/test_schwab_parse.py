"""Schwab's wire format, parsed into the neutral models. Every Schwab-ism
the rest of the system used to know about is asserted here and nowhere else."""
import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import pytest

from investbot.brokers.protocol import MarketHours, OrderRecord, Trade
from investbot.brokers.schwab.parse import (
    parse_hours,
    parse_orders,
    parse_tradable_quote,
    parse_transactions,
)
from investbot.errors import StaleQuoteError

FIX = Path(__file__).parent.parent / "fixtures"
UTC = dt.timezone.utc


def test_quote_time_is_epoch_milliseconds():
    """Treating it as seconds makes every quote read as decades stale."""
    entry = {"quote": {"quoteTime": 1788367571406, "bidPrice": "82.81", "askPrice": "82.9"}}
    q = parse_tradable_quote("VSGX", entry)
    assert q.quote_time == dt.datetime.fromtimestamp(1788367571.406, tz=UTC)
    assert q.bid == Decimal("82.81") and isinstance(q.bid, Decimal)


def test_quote_without_timestamp_is_refused():
    with pytest.raises(StaleQuoteError):
        parse_tradable_quote("VSGX", {"quote": {"bidPrice": "1", "askPrice": "2"}})


def test_quote_missing_a_side_is_refused():
    with pytest.raises(StaleQuoteError):
        parse_tradable_quote("X", {"quote": {"quoteTime": 1, "askPrice": "2"}})


def test_zero_ask_is_refused():
    with pytest.raises(StaleQuoteError):
        parse_tradable_quote("X", {"quote": {"quoteTime": 1, "bidPrice": "1", "askPrice": "0"}})


def test_crossed_market_is_refused():
    with pytest.raises(StaleQuoteError, match="crossed"):
        parse_tradable_quote("X", {"quote": {"quoteTime": 1, "bidPrice": "2", "askPrice": "1"}})


def test_hours_come_from_the_regular_session_window():
    payload = {"equity": {"EQ": {"isOpen": True, "sessionHours": {"regularMarket": [
        {"start": "2026-09-02T09:30:00-04:00", "end": "2026-09-02T16:00:00-04:00"}]}}}}
    hours = parse_hours(payload, dt.date(2026, 9, 2))
    assert hours == MarketHours(
        dt.datetime.fromisoformat("2026-09-02T09:30:00-04:00"),
        dt.datetime.fromisoformat("2026-09-02T16:00:00-04:00"))


def test_a_non_trading_day_is_none():
    """isOpen means 'today is a trading day', not 'open right now'."""
    assert parse_hours({"equity": {"EQ": {"isOpen": False}}}, dt.date(2026, 9, 5)) is None


def test_a_trading_day_with_no_session_window_is_none():
    """Fail closed: a shape change must refuse, not assume."""
    assert parse_hours({"equity": {"EQ": {"isOpen": True}}}, dt.date(2026, 9, 2)) is None


def test_malformed_hours_are_none():
    assert parse_hours({}, dt.date(2026, 9, 2)) is None


def test_orders_map_status_and_legs():
    payload = [{"orderId": 42, "status": "FILLED", "enteredTime": "2026-09-02T17:04:24+0000",
                "orderLegCollection": [{"instruction": "BUY", "quantity": 3,
                                        "instrument": {"symbol": "TIP"}}]}]
    (rec,) = parse_orders(payload)
    assert rec == OrderRecord(42, "TIP", "BUY", Decimal("3"), "FILLED", dt.date(2026, 9, 2))


@pytest.mark.parametrize("schwab,neutral", [
    ("PENDING_ACTIVATION", "WORKING"), ("QUEUED", "WORKING"), ("WORKING", "WORKING"),
    ("ACCEPTED", "WORKING"), ("FILLED", "FILLED"), ("CANCELED", "CANCELED"),
    ("REJECTED", "REJECTED"), ("EXPIRED", "EXPIRED"), ("REPLACED", "REPLACED"),
])
def test_order_statuses_map_onto_the_neutral_set(schwab, neutral):
    payload = [{"orderId": 1, "status": schwab, "orderLegCollection": [
        {"instruction": "BUY", "quantity": 1, "instrument": {"symbol": "X"}}]}]
    assert parse_orders(payload)[0].status == neutral


def test_an_unknown_status_fails_closed_as_working():
    """An order whose state we cannot read might still execute."""
    payload = [{"orderId": 1, "status": "SOMETHING_NEW", "orderLegCollection": [
        {"instruction": "BUY", "quantity": 1, "instrument": {"symbol": "X"}}]}]
    assert parse_orders(payload)[0].status == "WORKING"


def test_an_undated_order_has_no_entered_date():
    payload = [{"orderId": 1, "status": "WORKING", "orderLegCollection": [
        {"instruction": "BUY", "quantity": 1, "instrument": {"symbol": "X"}}]}]
    assert parse_orders(payload)[0].entered is None


def test_multi_leg_orders_yield_one_record_per_leg():
    payload = [{"orderId": 7, "status": "FILLED", "orderLegCollection": [
        {"instruction": "BUY", "quantity": 1, "instrument": {"symbol": "VTI"}},
        {"instruction": "SELL", "quantity": 2, "instrument": {"symbol": "BND"}}]}]
    assert [(r.symbol, r.side) for r in parse_orders(payload)] == [("VTI", "BUY"), ("BND", "SELL")]


def test_malformed_orders_are_skipped_not_fatal():
    payload = [{"nonsense": True}, "junk", {"orderId": 1, "status": "FILLED",
               "orderLegCollection": [{"instruction": "BUY", "instrument": {"symbol": "VTI"}}]}]
    assert [r.symbol for r in parse_orders(payload)] == ["VTI"]


def test_transactions_take_direction_from_the_sign_of_the_security_leg():
    """Schwab reports a sale as a negative amount and names no side."""
    txns = json.loads((FIX / "transactions.json").read_text(), parse_float=Decimal)
    trades = parse_transactions(txns)
    assert trades and all(t.side in ("Buy", "Sell") for t in trades)
    assert all(isinstance(t.quantity, Decimal) and t.quantity > 0 for t in trades)


def test_transaction_fees_are_summed_across_currency_legs():
    payload = [{"activityId": 1, "type": "TRADE", "status": "VALID",
                "tradeDate": "2026-08-24T14:12:31+0000", "netAmount": "89997.90",
                "transferItems": [
                    {"instrument": {"assetType": "CURRENCY", "symbol": "CURRENCY_USD"},
                     "amount": "2.0", "feeType": "SEC_FEE"},
                    {"instrument": {"assetType": "CURRENCY", "symbol": "CURRENCY_USD"},
                     "amount": "0.1", "feeType": "TAF_FEE"},
                    {"instrument": {"assetType": "COLLECTIVE_INVESTMENT", "symbol": "XLK"},
                     "amount": "-500.0", "price": "180.00"}]}]
    (t,) = parse_transactions(payload)
    assert t == Trade("1", "XLK", "", "Sell", Decimal("500.0"), Decimal("180.00"),
                      Decimal("2.1"), Decimal("89997.90"), dt.date(2026, 8, 24))


def test_a_buy_is_recognised_by_direction_not_by_a_label():
    payload = [{"activityId": 999, "type": "TRADE", "status": "VALID",
                "tradeDate": "2026-05-05T14:00:00+0000", "netAmount": "-20000.00",
                "transferItems": [
                    {"instrument": {"assetType": "COLLECTIVE_INVESTMENT", "symbol": "ICLN"},
                     "amount": "1000.0", "price": "20.00"}]}]
    (t,) = parse_transactions(payload)
    assert t.side == "Buy" and t.quantity == Decimal("1000.0") and t.fees is None


def test_non_valid_transactions_are_skipped():
    payload = [{"activityId": 1, "type": "TRADE", "status": "PENDING", "transferItems": []}]
    assert parse_transactions(payload) == []
