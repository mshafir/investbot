"""The Schwab order path. One POST per call, never retried.

Rules 1-4 from Broker.place_order's docstring are enforced here. The
retrying GET helper in transport.py must never be used for a POST: Schwab
has no idempotency key, so a retried placement can double-execute.
"""
import re

from ...errors import AmbiguousOutcomeError, OrderRejectedError
from ..http import classify
from ..protocol import PlaceableOrder, Placement
from .transport import BASE_URL, safe_path

PREVIEW_PATH = "/trader/v1/accounts/{}/previewOrder"
ORDERS_PATH = "/trader/v1/accounts/{}/orders"
_ORDER_LOCATION = re.compile(r"/accounts/\w+/orders/(\d+)")


def to_spec(order: PlaceableOrder) -> dict:
    """The Schwab JSON for one limit order. There is no market-order path."""
    return {
        "session": "NORMAL",
        "duration": "DAY",
        "orderType": "LIMIT",
        # A string, not a float: a float price reintroduces binary rounding.
        "price": str(order.limit_price),
        "orderLegCollection": [{
            "instruction": order.side,
            "quantity": order.shares,
            "instrument": {"assetType": "EQUITY", "symbol": order.symbol},
        }],
        "orderStrategyType": "SINGLE",
    }


def post_once(session, path: str, payload: dict, *, timeout: float = 30.0):
    """POST exactly once. Never retried, under any circumstance.

    Raises OrderRejectedError when Schwab cleanly refused (nothing placed) and
    AmbiguousOutcomeError when the outcome cannot be determined.
    """
    try:
        response = session.post(BASE_URL + path, json=payload, timeout=timeout)
    except Exception as exc:
        raise AmbiguousOutcomeError(
            f"Order POST to {safe_path(path)} failed without a response "
            f"({type(exc).__name__}: {exc}). The order MAY have been placed. "
            "Not retrying; reconcile against Schwab before acting."
        ) from exc

    outcome = classify(response.status_code)
    if outcome == "placed":
        return response
    if outcome == "rejected":
        raise OrderRejectedError(
            f"Schwab refused the order at {safe_path(path)} with "
            f"{response.status_code}. Nothing was placed."
        )
    raise AmbiguousOutcomeError(
        f"Order POST to {safe_path(path)} returned {response.status_code}. The "
        "order MAY have been placed. Not retrying; reconcile against Schwab."
    )


def extract_order_id(response) -> int | None:
    """Read the order id from the Location header.

    A successful placement carries no JSON body; the id is only in the header.
    """
    location = (getattr(response, "headers", None) or {}).get("Location")
    if not location:
        return None
    match = _ORDER_LOCATION.search(location)
    return int(match.group(1)) if match else None


def preview(session, account_hash: str, order: PlaceableOrder) -> None:
    """previewOrder validates without executing. It can never place."""
    post_once(session, PREVIEW_PATH.format(account_hash), to_spec(order))


def place(session, account_hash: str, order: PlaceableOrder) -> Placement:
    response = post_once(session, ORDERS_PATH.format(account_hash), to_spec(order))
    return Placement(order_id=extract_order_id(response))
