from decimal import Decimal

import pytest

from investbot.errors import (
    AuthError,
    APIError,
    ParseError,
    RateLimitError,
    SchwabServerError,
)
from investbot.brokers.schwab.transport import BASE_URL, get_json


class FakeResponse:
    def __init__(self, status_code, text="", headers=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}


class FakeSession:
    """Records calls and replays a scripted list of responses."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def get(self, url, params=None):
        self.calls.append((url, params))
        return self._responses.pop(0)


def test_returns_parsed_json():
    session = FakeSession([FakeResponse(200, '{"a": 1}')])
    assert get_json(session, "/trader/v1/accounts") == {"a": 1}


def test_builds_full_url_and_passes_params():
    session = FakeSession([FakeResponse(200, "{}")])
    get_json(session, "/marketdata/v1/quotes", {"symbols": "AAPL"})
    assert session.calls[0][0] == BASE_URL + "/marketdata/v1/quotes"
    assert session.calls[0][1] == {"symbols": "AAPL"}


def test_money_parses_as_decimal_not_float():
    session = FakeSession([FakeResponse(200, '{"marketValue": 1234.56}')])
    value = get_json(session, "/x")["marketValue"]
    assert isinstance(value, Decimal)
    assert value == Decimal("1234.56")


def test_retries_on_500_then_succeeds():
    session = FakeSession([FakeResponse(500), FakeResponse(200, '{"ok": true}')])
    slept = []
    assert get_json(session, "/x", sleep=slept.append) == {"ok": True}
    assert len(slept) == 1


def test_retries_on_429_then_succeeds():
    session = FakeSession([FakeResponse(429), FakeResponse(200, "{}")])
    assert get_json(session, "/x", sleep=lambda _: None) == {}


def test_backoff_is_exponential():
    session = FakeSession([FakeResponse(500), FakeResponse(500), FakeResponse(200, "{}")])
    slept = []
    get_json(session, "/x", sleep=slept.append)
    assert slept[1] > slept[0]


def test_honors_retry_after_header():
    session = FakeSession([FakeResponse(429, headers={"Retry-After": "7"}), FakeResponse(200, "{}")])
    slept = []
    get_json(session, "/x", sleep=slept.append)
    assert slept[0] == 7.0


def test_raises_rate_limit_after_exhausting_retries():
    session = FakeSession([FakeResponse(429)] * 4)
    with pytest.raises(RateLimitError):
        get_json(session, "/x", max_attempts=4, sleep=lambda _: None)


def test_raises_server_error_after_exhausting_retries():
    session = FakeSession([FakeResponse(503)] * 4)
    with pytest.raises(SchwabServerError):
        get_json(session, "/x", max_attempts=4, sleep=lambda _: None)


def test_401_raises_auth_error_without_retrying():
    session = FakeSession([FakeResponse(401)])
    with pytest.raises(AuthError):
        get_json(session, "/x", sleep=lambda _: None)
    assert len(session.calls) == 1


def test_404_raises_api_error_without_retrying():
    session = FakeSession([FakeResponse(404)])
    with pytest.raises(APIError):
        get_json(session, "/x", sleep=lambda _: None)
    assert len(session.calls) == 1


def test_unparseable_body_fails_closed():
    session = FakeSession([FakeResponse(200, "not json at all")])
    with pytest.raises(ParseError):
        get_json(session, "/x")


def test_error_messages_do_not_leak_account_hash():
    """Exception text is an output boundary; account hashes must be redacted."""
    account_hash = "0448472EF632B0BEC66D7F2E0971939926C321CE4F6EE817C5EE15BBB3539869"
    session = FakeSession([FakeResponse(400)])
    with pytest.raises(APIError) as excinfo:
        get_json(session, f"/trader/v1/accounts/{account_hash}/orders")
    assert account_hash not in str(excinfo.value)
    assert "/trader/v1/accounts/" in str(excinfo.value)


def test_auth_error_messages_do_not_leak_account_hash():
    account_hash = "ABCDEF0123456789ABCDEF0123456789"
    session = FakeSession([FakeResponse(401)])
    with pytest.raises(AuthError) as excinfo:
        get_json(session, f"/trader/v1/accounts/{account_hash}/transactions")
    assert account_hash not in str(excinfo.value)


def test_parse_error_messages_do_not_leak_account_hash():
    account_hash = "FEDCBA9876543210FEDCBA9876543210"
    session = FakeSession([FakeResponse(200, "not json")])
    with pytest.raises(ParseError) as excinfo:
        get_json(session, f"/trader/v1/accounts/{account_hash}/orders")
    assert account_hash not in str(excinfo.value)


def test_non_account_paths_are_unchanged_in_errors():
    session = FakeSession([FakeResponse(400)])
    with pytest.raises(APIError) as excinfo:
        get_json(session, "/marketdata/v1/quotes")
    assert "/marketdata/v1/quotes" in str(excinfo.value)
