"""The Schwab order path: spec shape, one POST, outcome classification."""
from decimal import Decimal

import pytest

from investbot.brokers.protocol import PlaceableOrder, Placement
from investbot.brokers.schwab.orders import (
    ORDERS_PATH,
    PREVIEW_PATH,
    extract_order_id,
    place,
    post_once,
    preview,
    to_spec,
)
from investbot.errors import AmbiguousOutcomeError, OrderRejectedError

ORDER = PlaceableOrder("VSGX", "BUY", 108, Decimal("82.85"))


class Response:
    def __init__(self, status, headers=None):
        self.status_code, self.headers = status, headers or {}


class Session:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def post(self, url, json=None, timeout=None):
        self.calls.append((url, json))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_spec_is_a_day_limit_order_with_a_string_price():
    spec = to_spec(ORDER)
    assert spec["orderType"] == "LIMIT" and spec["duration"] == "DAY"
    assert spec["orderStrategyType"] == "SINGLE" and spec["session"] == "NORMAL"
    assert spec["price"] == "82.85" and isinstance(spec["price"], str)   # never a float
    leg = spec["orderLegCollection"][0]
    assert leg == {"instruction": "BUY", "quantity": 108,
                   "instrument": {"assetType": "EQUITY", "symbol": "VSGX"}}


def test_a_sell_spec_carries_the_sell_instruction():
    spec = to_spec(PlaceableOrder("VSGX", "SELL", 5, Decimal("82.81")))
    assert spec["orderLegCollection"][0]["instruction"] == "SELL"
    assert spec["price"] == "82.81"


def test_place_posts_exactly_once_and_returns_the_location_id():
    s = Session(Response(201, {"Location": "/accounts/HASH/orders/1007803091832"}))
    assert place(s, "HASH", ORDER) == Placement(1007803091832)
    assert len(s.calls) == 1 and s.calls[0][0].endswith(ORDERS_PATH.format("HASH"))
    assert s.calls[0][1] == to_spec(ORDER)


def test_a_placement_without_a_location_header_is_still_a_placement():
    s = Session(Response(201))
    assert place(s, "HASH", ORDER) == Placement(None)


def test_a_clean_refusal_is_rejected_and_posts_once():
    s = Session(Response(400))
    with pytest.raises(OrderRejectedError):
        place(s, "HASH", ORDER)
    assert len(s.calls) == 1


@pytest.mark.parametrize("bad", [Response(408), Response(503), TimeoutError("t"),
                                 ConnectionError("reset")])
def test_ambiguity_raises_and_never_retries(bad):
    s = Session(bad, Response(201))   # a second response is available; it must not be used
    with pytest.raises(AmbiguousOutcomeError):
        place(s, "HASH", ORDER)
    assert len(s.calls) == 1


def test_preview_hits_the_preview_path_only():
    s = Session(Response(200))
    preview(s, "HASH", ORDER)
    assert s.calls[0][0].endswith(PREVIEW_PATH.format("HASH"))
    assert not s.calls[0][0].endswith("/orders")


def test_preview_rejection_surfaces_as_rejected():
    with pytest.raises(OrderRejectedError):
        preview(Session(Response(400)), "HASH", ORDER)


def test_the_account_hash_never_appears_in_an_error():
    s = Session(Response(400))
    with pytest.raises(OrderRejectedError) as exc:
        place(s, "SECRETHASH1234", ORDER)
    assert "SECRETHASH1234" not in str(exc.value)


def test_order_id_is_read_from_a_full_location_url():
    response = Response(201, headers={
        "Location": "https://api.schwabapi.com/trader/v1/accounts/HASH/orders/98765"})
    assert extract_order_id(response) == 98765


def test_unparseable_location_yields_none():
    assert extract_order_id(Response(201, headers={"Location": "nonsense"})) is None
    assert extract_order_id(Response(201)) is None


def test_post_once_returns_the_response_on_success():
    s = Session(Response(201))
    assert post_once(s, "/x", {}).status_code == 201
