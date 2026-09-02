"""Capture real Schwab payloads as redacted test fixtures.

Run once, after `investbot auth`, to ground the models in real data:

    uv run python scripts/capture_fixtures.py

Every payload is redacted before it touches disk. Review the files before
committing them.
"""
import datetime as dt
import json
import sys
from decimal import Decimal
from pathlib import Path

from investbot.brokers.schwab.auth import ensure_fresh, load_client, session_of
from investbot.config import load_settings
from investbot.errors import InvestbotError
from investbot.redact import redact_payload
from investbot.brokers.schwab.transport import get_json

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"

#: Schwab rejects orders/transactions queries reaching back more than 60 days.
LOOKBACK_DAYS = 59
SCHWAB_DATE_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def date_range() -> tuple[str, str]:
    """Schwab-formatted (start, end) covering the maximum allowed window."""
    now = dt.datetime.now(dt.timezone.utc)
    start = now - dt.timedelta(days=LOOKBACK_DAYS)
    return start.strftime(SCHWAB_DATE_FORMAT), now.strftime(SCHWAB_DATE_FORMAT)


def jsonable(obj):
    """Convert Decimals back to JSON numbers so fixtures match the wire format.

    Verified against live data: every numeric value Schwab returned round-trips
    Decimal -> float -> repr exactly, so this is lossless for real payloads.
    """
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, dict):
        return {k: jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [jsonable(v) for v in obj]
    return obj


def save(name: str, payload) -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    path = FIXTURES / f"{name}.json"
    path.write_text(json.dumps(jsonable(redact_payload(payload)), indent=2))
    print(f"  wrote {path.name}")


def main() -> int:
    settings = load_settings()
    client = load_client(settings)
    ensure_fresh(client)
    session = session_of(client)

    print("Capturing account numbers...")
    account_numbers = get_json(session, "/trader/v1/accounts/accountNumbers")
    save("account_numbers", account_numbers)

    print("Capturing accounts with positions...")
    accounts = get_json(session, "/trader/v1/accounts", {"fields": "positions"})
    save("accounts_with_positions", accounts)

    # The un-redacted hash is needed for per-account calls but is never saved.
    account_hash = account_numbers[0]["hashValue"]

    start, end = date_range()

    # Both endpoints REQUIRE an explicit date range; omitting it returns 400.
    print("Capturing orders...")
    save(
        "orders",
        get_json(
            session,
            f"/trader/v1/accounts/{account_hash}/orders",
            {"fromEnteredTime": start, "toEnteredTime": end},
        ),
    )

    print("Capturing transactions...")
    save(
        "transactions",
        get_json(
            session,
            f"/trader/v1/accounts/{account_hash}/transactions",
            {"types": "TRADE", "startDate": start, "endDate": end},
        ),
    )

    symbols = sorted(
        {
            p["instrument"]["symbol"]
            for acct in accounts
            for p in acct["securitiesAccount"].get("positions", [])
        }
    )
    if symbols:
        print(f"Capturing quotes for {len(symbols)} symbols...")
        try:
            save("quotes", get_json(session, "/marketdata/v1/quotes",
                                    {"symbols": ",".join(symbols)}))
        except InvestbotError as exc:
            # Market Data is a separately approved entitlement.
            print(f"  SKIPPED quotes: {exc}")

    print("Done. Review the fixtures for leaked identifiers before committing.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
