import datetime as dt
from types import SimpleNamespace

import pytest

from investbot.brokers.schwab.auth import (
    REFRESH_TOKEN_LIFETIME,
    TokenStatus,
    ensure_fresh,
    session_of,
    token_status,
)
from investbot.errors import TokenExpiredError

UTC = dt.timezone.utc


def fake_client(age_seconds: int, session="SESSION"):
    """Mimic the schwab-py Client surface we actually depend on."""
    created = int(dt.datetime(2026, 8, 1, tzinfo=UTC).timestamp())
    return SimpleNamespace(
        session=session,
        token_metadata=SimpleNamespace(
            creation_timestamp=created,
            token_age=lambda: age_seconds,
        ),
    )


def at(created_offset_seconds: int) -> dt.datetime:
    return dt.datetime(2026, 8, 1, tzinfo=UTC) + dt.timedelta(seconds=created_offset_seconds)


def test_status_reports_age_and_expiry():
    client = fake_client(age_seconds=3600)
    status = token_status(client, now=at(3600))
    assert status.age == dt.timedelta(hours=1)
    assert status.expires_at == dt.datetime(2026, 8, 1, tzinfo=UTC) + REFRESH_TOKEN_LIFETIME
    assert status.remaining == REFRESH_TOKEN_LIFETIME - dt.timedelta(hours=1)
    assert not status.is_expired


def test_fresh_token_does_not_need_reauth():
    status = token_status(fake_client(0), now=at(0))
    assert not status.needs_reauth_soon


def test_warns_inside_36_hours_of_expiry():
    age = int(REFRESH_TOKEN_LIFETIME.total_seconds()) - 35 * 3600
    status = token_status(fake_client(age), now=at(age))
    assert status.needs_reauth_soon
    assert not status.is_expired


def test_token_past_seven_days_is_expired():
    age = int(REFRESH_TOKEN_LIFETIME.total_seconds()) + 1
    status = token_status(fake_client(age), now=at(age))
    assert status.is_expired
    assert status.remaining <= dt.timedelta(0)


def test_ensure_fresh_raises_on_expired_token():
    age = int(REFRESH_TOKEN_LIFETIME.total_seconds()) + 60
    with pytest.raises(TokenExpiredError):
        ensure_fresh(fake_client(age), now=at(age))


def test_ensure_fresh_returns_status_when_valid():
    status = ensure_fresh(fake_client(120), now=at(120))
    assert isinstance(status, TokenStatus)


def test_session_of_returns_underlying_session():
    assert session_of(fake_client(0, session="S")) == "S"
