"""Typed, read-only access to the Schwab Trader and Market Data APIs.

Every method verifies token freshness before issuing a request, so an
expired token can never produce a partially completed operation.
"""
import datetime as dt

from .brokers.schwab.auth import TokenStatus, ensure_fresh, load_client, session_of, token_status
from .config import Settings
from .brokers.schwab.parse import (
    parse_account_numbers,
    parse_accounts,
    parse_quotes,
)
from .models import Account, AccountRef, Quote
from .redact import redact_payload
from .brokers.schwab.transport import get_json

UTC = dt.timezone.utc

#: Schwab rejects orders and transactions queries reaching back beyond 60 days.
MAX_LOOKBACK = dt.timedelta(days=59)

#: Schwab's expected timestamp format for date-range parameters.
SCHWAB_DATE_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _default_range(
    start: dt.datetime | None, end: dt.datetime | None
) -> tuple[str, str]:
    """Schwab-formatted (start, end), defaulting to the widest allowed window.

    Both the orders and transactions endpoints return 400 when the range is
    omitted, so it is always sent.
    """
    end = end or dt.datetime.now(UTC)
    start = start or (end - MAX_LOOKBACK)
    return start.strftime(SCHWAB_DATE_FORMAT), end.strftime(SCHWAB_DATE_FORMAT)


class InvestbotClient:
    """Read-only Schwab client. Contains no order-placement code by design."""

    def __init__(self, schwab_client):
        self._schwab = schwab_client
        self._session = session_of(schwab_client)

    @classmethod
    def from_settings(cls, settings: Settings) -> "InvestbotClient":
        return cls(load_client(settings))

    def token_status(self) -> TokenStatus:
        return token_status(self._schwab)

    def _get(self, path: str, params: dict | None = None):
        ensure_fresh(self._schwab)
        return get_json(self._session, path, params)

    def get_account_refs(self) -> list[AccountRef]:
        """Account numbers and the opaque hashes used for per-account calls."""
        return parse_account_numbers(self._get("/trader/v1/accounts/accountNumbers"))

    def get_accounts(self) -> list[Account]:
        """All linked accounts with balances and positions."""
        return parse_accounts(self._get("/trader/v1/accounts", {"fields": "positions"}))

    def get_quotes(self, symbols: list[str]) -> list[Quote]:
        """Live quotes. Requires the Market Data entitlement."""
        if not symbols:
            return []
        payload = self._get(
            "/marketdata/v1/quotes", {"symbols": ",".join(sorted(set(symbols)))}
        )
        return parse_quotes(payload)

    def get_orders(
        self,
        account_hash: str,
        *,
        start: dt.datetime | None = None,
        end: dt.datetime | None = None,
    ) -> list[dict]:
        """Orders for one account, redacted. Unmodeled in v1."""
        from_time, to_time = _default_range(start, end)
        return redact_payload(
            self._get(
                f"/trader/v1/accounts/{account_hash}/orders",
                {"fromEnteredTime": from_time, "toEnteredTime": to_time},
            )
        )

    def get_transactions(
        self,
        account_hash: str,
        *,
        start: dt.datetime | None = None,
        end: dt.datetime | None = None,
        types: str = "TRADE",
    ) -> list[dict]:
        """Transactions for one account, redacted. Unmodeled in v1."""
        start_date, end_date = _default_range(start, end)
        return redact_payload(
            self._get(
                f"/trader/v1/accounts/{account_hash}/transactions",
                {"types": types, "startDate": start_date, "endDate": end_date},
            )
        )
