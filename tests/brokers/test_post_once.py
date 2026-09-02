from decimal import Decimal

import pytest

from investbot.errors import AmbiguousOutcomeError, OrderRejectedError
from investbot.brokers.schwab.orders import extract_order_id, post_once
from investbot.execute import is_armed
from investbot.risk import RiskLimits


def limits(execution_enabled):
    return RiskLimits(
        allowed_symbols=frozenset({"VTI"}),
        allowed_asset_types=frozenset({"EQUITY"}),
        max_order_value=Decimal("5000"),
        max_position_pct=Decimal("1"),
        max_orders_per_day=5,
        allow_options=False, allow_margin=False, allow_short=False,
        execution_enabled=execution_enabled, max_spread_bp=25,
    )


@pytest.mark.parametrize("enabled,live,expected", [
    (False, False, False),
    (True, False, False),
    (False, True, False),
    (True, True, True),
])
def test_both_flags_are_required_to_arm(enabled, live, expected):
    """Neither flag alone may arm execution."""
    assert is_armed(limits(enabled), live) is expected


class Response:
    def __init__(self, status_code, headers=None):
        self.status_code = status_code
        self.headers = headers or {}


class CountingSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    def post(self, url, json=None, timeout=None):
        self.calls += 1
        if self.calls > 1:
            raise AssertionError("post_once retried -- this can double-execute")
        result = self._responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def test_successful_post_returns_the_response():
    session = CountingSession([Response(201)])
    assert post_once(session, "/x", {}).status_code == 201
    assert session.calls == 1


def test_a_network_error_is_ambiguous_and_never_retried():
    session = CountingSession([ConnectionError("connection reset")])
    with pytest.raises(AmbiguousOutcomeError):
        post_once(session, "/x", {})
    assert session.calls == 1


def test_a_timeout_is_ambiguous():
    with pytest.raises(AmbiguousOutcomeError):
        post_once(CountingSession([TimeoutError("read timeout")]), "/x", {})


def test_a_500_is_ambiguous_not_a_rejection():
    """Schwab may have accepted the order before failing to respond."""
    with pytest.raises(AmbiguousOutcomeError):
        post_once(CountingSession([Response(500)]), "/x", {})


def test_a_408_is_ambiguous():
    with pytest.raises(AmbiguousOutcomeError):
        post_once(CountingSession([Response(408)]), "/x", {})


def test_a_400_is_a_clean_rejection():
    """A validation failure means nothing was placed; the run may continue."""
    with pytest.raises(OrderRejectedError):
        post_once(CountingSession([Response(400)]), "/x", {})


def test_a_401_is_a_clean_rejection():
    with pytest.raises(OrderRejectedError):
        post_once(CountingSession([Response(401)]), "/x", {})


def test_error_messages_redact_the_account_hash():
    path = "/trader/v1/accounts/ABCDEF0123456789ABCDEF/orders"
    with pytest.raises(OrderRejectedError) as excinfo:
        post_once(CountingSession([Response(400)]), path, {})
    assert "ABCDEF0123456789ABCDEF" not in str(excinfo.value)


def test_order_id_is_read_from_the_location_header():
    response = Response(201, headers={
        "Location": "https://api.schwabapi.com/trader/v1/accounts/HASH/orders/98765"})
    assert extract_order_id(response) == 98765


def test_missing_location_header_yields_none():
    assert extract_order_id(Response(201)) is None


def test_unparseable_location_yields_none():
    assert extract_order_id(Response(201, headers={"Location": "nonsense"})) is None
