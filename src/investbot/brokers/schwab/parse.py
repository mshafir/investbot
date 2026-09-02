"""Schwab wire format -> neutral models. Every Schwab-ism lives here.

Verified against live captures, not documentation:
  * quoteTime is epoch MILLISECONDS.
  * markets.isOpen means "today is a trading day", not "open right now";
    the regularMarket window is the real answer.
  * a sale is a negative amount on the security leg; no side is named.
  * fees arrive as separate CURRENCY legs and must be summed.
  * ETFs report as assetType COLLECTIVE_INVESTMENT; there is no ETF type.
  * unquotable symbols sit under an `errors` key instead of failing.
"""
import datetime as dt
from decimal import Decimal
from typing import Any

from pydantic import ValidationError

from ...errors import ParseError, StaleQuoteError
from ...models import Account, AccountRef, Balances, Position, Quote
from ..protocol import MarketHours, OrderRecord, Trade, TradableQuote

UTC = dt.timezone.utc
ZERO = Decimal("0")
_CURRENCY = "CURRENCY"

#: Schwab order statuses -> the neutral vocabulary in protocol.ORDER_STATUSES.
#: Anything unlisted maps to WORKING: an order we cannot classify may still
#: execute, so it must count as live.
_STATUS = {
    "AWAITING_PARENT_ORDER": "WORKING", "AWAITING_CONDITION": "WORKING",
    "AWAITING_STOP_CONDITION": "WORKING", "AWAITING_MANUAL_REVIEW": "WORKING",
    "ACCEPTED": "WORKING", "AWAITING_UR_OUT": "WORKING",
    "PENDING_ACTIVATION": "WORKING", "QUEUED": "WORKING", "WORKING": "WORKING",
    "NEW": "WORKING", "AWAITING_RELEASE_TIME": "WORKING",
    "PENDING_ACKNOWLEDGEMENT": "WORKING", "PENDING_RECALL": "WORKING",
    "FILLED": "FILLED", "CANCELED": "CANCELED", "PENDING_CANCEL": "CANCELED",
    "REJECTED": "REJECTED", "EXPIRED": "EXPIRED", "REPLACED": "REPLACED",
    "PENDING_REPLACE": "REPLACED", "UNKNOWN": "WORKING",
}


# -- accounts -----------------------------------------------------------------


def parse_accounts(payload: Any) -> list[Account]:
    """Parse the /trader/v1/accounts response."""
    try:
        accounts = []
        for entry in payload:
            securities = entry["securitiesAccount"]
            accounts.append(
                Account(
                    account_number=str(securities["accountNumber"]),
                    account_type=securities.get("type", "UNKNOWN"),
                    balances=Balances(**securities.get("currentBalances", {})),
                    positions=[Position(**p) for p in securities.get("positions", [])],
                )
            )
        return accounts
    except (KeyError, TypeError, ValidationError) as exc:
        raise ParseError(f"Unexpected accounts payload: {exc}") from exc


def parse_account_numbers(payload: Any) -> list[AccountRef]:
    """Parse the /trader/v1/accounts/accountNumbers response."""
    try:
        return [AccountRef(**entry) for entry in payload]
    except (KeyError, TypeError, ValidationError) as exc:
        raise ParseError(f"Unexpected accountNumbers payload: {exc}") from exc


# -- quotes -------------------------------------------------------------------


def parse_quotes(payload: Any) -> list[Quote]:
    """Parse the /marketdata/v1/quotes response (a symbol-keyed mapping)
    into the inspection Quote.

    Schwab reports unquotable symbols under an ``errors`` key rather than
    failing the request, so that entry is skipped rather than parsed.
    """
    if not isinstance(payload, dict):
        raise ParseError(f"Expected a quotes mapping, got {type(payload).__name__}")
    try:
        quotes = []
        for symbol, entry in payload.items():
            if symbol == "errors" or not isinstance(entry, dict):
                continue
            detail = entry.get("quote", {})
            quotes.append(
                Quote(
                    symbol=symbol,
                    last_price=detail.get("lastPrice", Decimal("0")),
                    bid_price=detail.get("bidPrice", Decimal("0")),
                    ask_price=detail.get("askPrice", Decimal("0")),
                    net_change=detail.get("netChange", Decimal("0")),
                    net_percent_change=detail.get("netPercentChange", Decimal("0")),
                    total_volume=detail.get("totalVolume", 0),
                )
            )
        return quotes
    except (AttributeError, TypeError, ValidationError) as exc:
        raise ParseError(f"Unexpected quotes payload: {exc}") from exc


def parse_tradable_quote(symbol: str, entry: dict) -> TradableQuote:
    """Bid, ask and timestamp from one entry of the quotes payload. Refuses
    anything a marketable limit could not be priced from. Freshness is the
    caller's check (market.validate_quote); this only reads the wire."""
    quote = (entry or {}).get("quote") or {}
    raw_time = quote.get("quoteTime")
    if raw_time is None:
        raise StaleQuoteError(f"{symbol}: quote carries no timestamp.")
    # quoteTime is epoch milliseconds.
    quote_time = dt.datetime.fromtimestamp(int(raw_time) / 1000, tz=UTC)
    bid, ask = quote.get("bidPrice"), quote.get("askPrice")
    if bid is None or ask is None:
        raise StaleQuoteError(f"{symbol}: quote is missing a bid or ask.")
    bid, ask = Decimal(str(bid)), Decimal(str(ask))
    if bid <= 0 or ask <= 0:
        raise StaleQuoteError(f"{symbol}: non-positive bid or ask ({bid}/{ask}).")
    if bid > ask:
        raise StaleQuoteError(f"{symbol}: crossed market, bid {bid} above ask {ask}.")
    return TradableQuote(symbol=symbol, bid=bid, ask=ask, quote_time=quote_time)


# -- market hours -------------------------------------------------------------


def parse_hours(payload: Any, day: dt.date) -> MarketHours | None:
    """The regular equity session, or None for a non-trading day or a
    payload that does not carry one. Both refuse to trade upstream."""
    try:
        eq = payload["equity"]["EQ"]
        if not bool(eq["isOpen"]):
            return None
        window = eq["sessionHours"]["regularMarket"][0]
        return MarketHours(
            open=dt.datetime.fromisoformat(window["start"]),
            close=dt.datetime.fromisoformat(window["end"]),
        )
    except (KeyError, IndexError, TypeError, ValueError):
        return None


# -- orders -------------------------------------------------------------------


def _entered(entry: dict) -> dt.date | None:
    raw = entry.get("enteredTime")
    if not raw:
        return None
    try:
        return dt.datetime.strptime(str(raw)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def parse_orders(payload: Any) -> list[OrderRecord]:
    """One record per leg. Malformed entries are skipped, never fatal: a
    reconciliation that crashes on one odd order protects nothing."""
    records: list[OrderRecord] = []
    for entry in payload or []:
        if not isinstance(entry, dict):
            continue
        status = _STATUS.get(str(entry.get("status", "")).upper(), "WORKING")
        order_id = entry.get("orderId")
        entered = _entered(entry)
        for leg in entry.get("orderLegCollection") or []:
            try:
                records.append(OrderRecord(
                    order_id=int(order_id) if order_id is not None else None,
                    symbol=leg["instrument"]["symbol"],
                    side=leg["instruction"],
                    quantity=Decimal(str(leg.get("quantity", "0"))),
                    status=status,
                    entered=entered,
                ))
            except (KeyError, TypeError):
                continue
    return records


# -- transactions -------------------------------------------------------------


def _trade_date(raw: str) -> dt.date:
    try:
        return dt.datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
    except ValueError as exc:
        raise ParseError(f"unparseable transaction time {raw!r}") from exc


def parse_transactions(payload: Any) -> list[Trade]:
    """Fills from the transactions endpoint.

    Direction comes from the sign of the security leg, never from a label:
    Schwab reports a sale as a negative amount and does not name the side.
    """
    trades: list[Trade] = []
    for txn in payload or []:
        if txn.get("type") != "TRADE" or txn.get("status") != "VALID":
            continue
        items = txn.get("transferItems") or []
        fees = sum(
            (Decimal(str(i.get("amount", "0"))) for i in items if i.get("feeType")),
            ZERO,
        )
        for item in items:
            instrument = item.get("instrument") or {}
            if instrument.get("assetType") == _CURRENCY or item.get("feeType"):
                continue
            symbol = instrument.get("symbol")
            amount = Decimal(str(item.get("amount", "0")))
            if not symbol or amount == ZERO:
                continue
            price = item.get("price")
            trades.append(Trade(
                external_id=(str(txn["activityId"])
                             if txn.get("activityId") is not None else None),
                symbol=symbol,
                description=instrument.get("description") or "",
                side="Buy" if amount > ZERO else "Sell",
                quantity=abs(amount),
                price=Decimal(str(price)) if price is not None else None,
                fees=fees or None,
                amount=(Decimal(str(txn["netAmount"]))
                        if txn.get("netAmount") is not None else None),
                trade_date=_trade_date(txn.get("tradeDate") or txn.get("time")),
            ))
    return trades
