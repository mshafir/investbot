"""Every registered connector must pass these. A connector is added to
CONNECTORS below; a PR that adds one to brokers.REGISTRY without adding it
here fails test_registry_and_conformance_cover_the_same_connectors in
tests/test_boundaries.py.

Each entry is a factory taking a `transport_outcome` in
{"placed", "rejected", "ambiguous", "timeout"} and returning a Broker whose
place_order will meet that outcome. For SchwabBroker the factory injects a
counting fake HTTP session; for FakeBroker it sets place_outcome.

Named test_conformance.py rather than the spec's conformance.py so the
default collector (`test_*.py`) picks it up.
"""
from decimal import Decimal

import pytest

from investbot.brokers.fake import FakeBroker
from investbot.brokers.protocol import Broker, PlaceableOrder, Placement
from investbot.brokers.schwab import SchwabBroker
from investbot.errors import AmbiguousOutcomeError, OrderRejectedError
from investbot.models import AccountRef

REF = AccountRef(accountNumber="123456789", hashValue="HASH")
ORDER = PlaceableOrder("VTI", "BUY", 1, Decimal("100.00"))


class CountingSession:
    def __init__(self, outcome):
        self.outcome, self.posts, self.urls = outcome, 0, []

    def post(self, url, json=None, timeout=None):
        self.posts += 1
        self.urls.append(url)
        if self.outcome == "timeout":
            raise TimeoutError("simulated")
        status = {"placed": 201, "rejected": 400, "ambiguous": 503}[self.outcome]
        headers = {"Location": "/accounts/HASH/orders/7"} if status == 201 else {}
        return type("R", (), {"status_code": status, "headers": headers})()


def schwab(outcome):
    session = CountingSession(outcome)
    broker = SchwabBroker(schwab_client=object(), session=session)
    broker._test_session = session          # so tests can count
    return broker


def fake(outcome):
    return FakeBroker(refs=[REF], place_outcome="ambiguous" if outcome == "timeout" else outcome)


CONNECTORS = {"schwab": schwab, "fake": fake}


def attempts(broker) -> int:
    if hasattr(broker, "_test_session"):
        return broker._test_session.posts
    return len(broker.placements) + len(broker.previews)


@pytest.fixture(autouse=True)
def _no_token_check(monkeypatch):
    monkeypatch.setattr("investbot.brokers.schwab.ensure_fresh", lambda c: None)


@pytest.mark.parametrize("name", CONNECTORS)
def test_satisfies_the_protocol(name):
    assert isinstance(CONNECTORS[name]("placed"), Broker)


@pytest.mark.parametrize("name", CONNECTORS)
def test_place_attempts_exactly_once_on_success(name):
    b = CONNECTORS[name]("placed")
    assert isinstance(b.place_order(REF, ORDER), Placement)
    assert attempts(b) == 1


@pytest.mark.parametrize("name", CONNECTORS)
def test_a_clean_refusal_raises_rejected_and_attempts_at_most_once(name):
    b = CONNECTORS[name]("rejected")
    with pytest.raises(OrderRejectedError):
        b.place_order(REF, ORDER)
    assert attempts(b) <= 1


@pytest.mark.parametrize("name", CONNECTORS)
@pytest.mark.parametrize("outcome", ["ambiguous", "timeout"])
def test_an_unknown_outcome_raises_ambiguous_and_never_retries(name, outcome):
    b = CONNECTORS[name](outcome)
    with pytest.raises(AmbiguousOutcomeError):
        b.place_order(REF, ORDER)
    assert attempts(b) <= 1


@pytest.mark.parametrize("name", CONNECTORS)
def test_rejected_and_ambiguous_are_distinct_exceptions(name):
    """The caller continues after one and aborts after the other; a
    connector that raises the wrong one defeats the whole pipeline."""
    with pytest.raises(OrderRejectedError):
        CONNECTORS[name]("rejected").place_order(REF, ORDER)
    with pytest.raises(AmbiguousOutcomeError):
        CONNECTORS[name]("ambiguous").place_order(REF, ORDER)
    assert not issubclass(AmbiguousOutcomeError, OrderRejectedError)


@pytest.mark.parametrize("name", CONNECTORS)
def test_preview_never_places(name):
    """Whatever a connector does on preview, no order may result."""
    b = CONNECTORS[name]("placed")
    b.preview_order(REF, ORDER)
    if hasattr(b, "placements"):                       # FakeBroker
        assert b.placements == []
    else:                                              # SchwabBroker
        assert all(not u.rstrip("/").endswith("/orders") for u in b._test_session.urls)
        assert all("previewOrder" in u for u in b._test_session.urls)
