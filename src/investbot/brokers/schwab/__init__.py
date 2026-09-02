"""The Schwab connector. Everything Schwab-specific is in this package.

auth.py owns schwab-py, transport.py the retrying GET, parse.py the wire
format, orders.py the one POST, exports.py the CSV importers. This module
is the Broker that ties them together.
"""
import datetime as dt
from typing import Sequence

from ...models import Account, AccountRef
from ...redact import redact_payload
from ..protocol import (
    MarketHours,
    OrderRecord,
    PlaceableOrder,
    Placement,
    TokenStatus,
    Trade,
    TradableQuote,
)
from . import orders as _orders
from .auth import ensure_fresh, load_client, login, login_manual, session_of, token_status
from .parse import (
    parse_account_numbers,
    parse_accounts,
    parse_hours,
    parse_orders,
    parse_tradable_quote,
    parse_transactions,
)
from .transport import get_json

UTC = dt.timezone.utc

#: Schwab rejects orders and transactions queries reaching back beyond 60 days.
MAX_LOOKBACK = dt.timedelta(days=59)

#: Schwab's expected timestamp format for date-range parameters.
DATE_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

ACCOUNTS_PATH = "/trader/v1/accounts"
ACCOUNT_NUMBERS_PATH = "/trader/v1/accounts/accountNumbers"
QUOTES_PATH = "/marketdata/v1/quotes"
MARKET_HOURS_PATH = "/marketdata/v1/markets"


class SchwabBroker:
    """Every read verifies token freshness first, so an expired token can
    never produce a partially completed operation."""

    def __init__(self, schwab_client, session=None):
        self._schwab = schwab_client
        self._session = session if session is not None else session_of(schwab_client)

    @classmethod
    def from_settings(cls, settings) -> "SchwabBroker":
        return cls(load_client(settings))

    @classmethod
    def authorize(cls, settings, manual: bool = False) -> "SchwabBroker":
        """The OAuth login. Resets Schwab's 7-day refresh-token clock."""
        return cls(login_manual(settings) if manual else login(settings))

    def _get(self, path: str, params: dict | None = None):
        ensure_fresh(self._schwab)
        return get_json(self._session, path, params)

    def _range(self, since: dt.date) -> tuple[str, str]:
        """Schwab-formatted (start, end), clamped to the widest allowed
        window. Both the orders and transactions endpoints return 400 when
        the range is omitted, so it is always sent."""
        end = dt.datetime.now(UTC)
        start = max(dt.datetime.combine(since, dt.time.min, tzinfo=UTC), end - MAX_LOOKBACK)
        return start.strftime(DATE_FORMAT), end.strftime(DATE_FORMAT)

    def token_status(self) -> TokenStatus:
        return token_status(self._schwab)

    def accounts(self) -> list[Account]:
        return parse_accounts(self._get(ACCOUNTS_PATH, {"fields": "positions"}))

    def account_refs(self) -> list[AccountRef]:
        return parse_account_numbers(self._get(ACCOUNT_NUMBERS_PATH))

    def quotes(self, symbols: Sequence[str]) -> dict[str, TradableQuote]:
        if not symbols:
            return {}
        payload = self._get(QUOTES_PATH, {"symbols": ",".join(sorted(set(symbols)))})
        out: dict[str, TradableQuote] = {}
        for symbol in symbols:
            entry = payload.get(symbol) if isinstance(payload, dict) else None
            if entry is None:
                continue          # unquotable symbols sit under `errors`; absent here
            try:
                out[symbol] = parse_tradable_quote(symbol, entry)
            except Exception:
                continue          # a malformed entry is "no quote", refused upstream
        return out

    def market_hours(self, day: dt.date) -> MarketHours | None:
        payload = self._get(MARKET_HOURS_PATH, {"markets": "equity", "date": day.isoformat()})
        return parse_hours(payload, day)

    def orders(self, account: AccountRef, *, since: dt.date) -> list[OrderRecord]:
        start, end = self._range(since)
        payload = self._get(f"/trader/v1/accounts/{account.hash_value}/orders",
                            {"fromEnteredTime": start, "toEnteredTime": end})
        return parse_orders(redact_payload(payload))

    def transactions(self, account: AccountRef, *, since: dt.date) -> list[Trade]:
        start, end = self._range(since)
        payload = self._get(f"/trader/v1/accounts/{account.hash_value}/transactions",
                            {"types": "TRADE", "startDate": start, "endDate": end})
        return parse_transactions(redact_payload(payload))

    def preview_order(self, account: AccountRef, order: PlaceableOrder) -> None:
        ensure_fresh(self._schwab)
        _orders.preview(self._session, account.hash_value, order)

    def place_order(self, account: AccountRef, order: PlaceableOrder) -> Placement:
        ensure_fresh(self._schwab)
        return _orders.place(self._session, account.hash_value, order)
