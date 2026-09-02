import datetime as dt
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from investbot import mcp_server
from investbot.brokers.protocol import TokenStatus, TradableQuote
from investbot.errors import TokenExpiredError
from investbot.models import Account, Balances, Instrument, Position

UTC = dt.timezone.utc


def sample_account():
    return Account(
        account_number="123456789",
        account_type="MARGIN",
        balances=Balances(
            cashBalance=Decimal("1000"), liquidationValue=Decimal("10000")
        ),
        positions=[
            Position(
                instrument=Instrument(symbol="VTI", assetType="COLLECTIVE_INVESTMENT"),
                longQuantity=Decimal("10"),
                shortQuantity=Decimal("0"),
                averagePrice=Decimal("200"),
                marketValue=Decimal("2500"),
                currentDayProfitLoss=Decimal("15"),
                longOpenProfitLoss=Decimal("500"),
            )
        ],
    )


def patch_client(monkeypatch, **overrides):
    fake = SimpleNamespace(
        accounts=lambda: [sample_account()],
        quotes=lambda symbols: {
            "VTI": TradableQuote("VTI", Decimal("250.20"), Decimal("250.25"),
                                 dt.datetime(2026, 9, 2, 15, 0, tzinfo=UTC))
        },
        token_status=lambda: TokenStatus(
            age=dt.timedelta(days=1),
            expires_at=dt.datetime.now(UTC) + dt.timedelta(days=6),
            remaining=dt.timedelta(days=6),
        ),
    )
    for key, value in overrides.items():
        setattr(fake, key, value)
    monkeypatch.setattr(mcp_server, "_get_broker", lambda: fake)
    return fake


def test_get_positions_returns_structured_data(monkeypatch):
    patch_client(monkeypatch)
    result = mcp_server.get_positions()
    assert result["accounts"][0]["positions"][0]["symbol"] == "VTI"


def test_positions_are_json_serializable(monkeypatch):
    patch_client(monkeypatch)
    json.dumps(mcp_server.get_positions())


def test_all_tools_are_json_serializable(monkeypatch):
    patch_client(monkeypatch)
    for tool in (
        mcp_server.token_status,
        mcp_server.get_positions,
        mcp_server.get_balances,
        mcp_server.get_allocation,
    ):
        json.dumps(tool())
    json.dumps(mcp_server.get_quotes(["VTI"]))


def test_account_numbers_are_redacted(monkeypatch):
    patch_client(monkeypatch)
    for tool in (mcp_server.get_positions, mcp_server.get_balances,
                 mcp_server.get_allocation):
        assert "123456789" not in json.dumps(tool())


def test_errors_are_returned_not_raised(monkeypatch):
    def boom():
        raise TokenExpiredError("token is dead")

    patch_client(monkeypatch, accounts=boom)
    result = mcp_server.get_positions()
    assert "error" in result
    assert "token is dead" in result["error"]
    assert "TokenExpiredError" in result["error"]


def test_token_status_tool_reports_remaining_time(monkeypatch):
    patch_client(monkeypatch)
    result = mcp_server.token_status()
    assert result["hours_remaining"] == pytest.approx(144, abs=1)
    assert result["needs_reauth_soon"] is False
    assert result["is_expired"] is False


def test_allocation_tool_returns_percentages(monkeypatch):
    patch_client(monkeypatch)
    result = mcp_server.get_allocation()
    assert result["accounts"][0]["by_symbol"]["VTI"] == pytest.approx(1.0)
    assert result["accounts"][0]["by_asset_type"]["COLLECTIVE_INVESTMENT"] == pytest.approx(1.0)


def test_balances_tool_reports_cash_drag(monkeypatch):
    patch_client(monkeypatch)
    result = mcp_server.get_balances()
    assert result["accounts"][0]["cash_drag"] == pytest.approx(0.1)


def test_quotes_tool_returns_bid_and_ask(monkeypatch):
    patch_client(monkeypatch)
    result = mcp_server.get_quotes(["VTI"])
    (q,) = result["quotes"]
    assert q["bid_price"] == pytest.approx(250.20)
    assert q["ask_price"] == pytest.approx(250.25)
    assert q["quote_time"].startswith("2026-09-02")


def test_server_registers_the_core_read_tools():
    """Subset, not equality: later subsystems add tools to this same server."""
    import asyncio

    names = {t.name for t in asyncio.run(mcp_server.server.list_tools())}
    assert {
        "token_status", "get_positions", "get_balances",
        "get_allocation", "get_quotes",
    } <= names
