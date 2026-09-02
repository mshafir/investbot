import asyncio
import datetime as dt
import json
from decimal import Decimal
from types import SimpleNamespace

from investbot import mcp_server
from investbot.errors import InvestbotError
from investbot.funds import FOSSIL_PROXY_CAVEAT
from investbot.models import Account, Balances, Instrument, Position
from investbot.policy import AllocationPolicy, AssetClass

POLICY = AllocationPolicy(
    classes=(
        AssetClass("equity", Decimal("0.6"), ("VTI",)),
        AssetClass("bonds", Decimal("0.4"), ("BND",)),
    ),
    registrations={"6789": "roth"},
    cash_equivalents=frozenset(), cash_yields={},
    candidates=("BND",), min_order_value=Decimal("50"),
)


def account():
    return Account(
        account_number="123456789", account_type="MARGIN",
        balances=Balances(cashBalance=Decimal("0"), liquidationValue=Decimal("1000")),
        positions=[
            Position(
                instrument=Instrument(symbol="VTI", assetType="COLLECTIVE_INVESTMENT"),
                longQuantity=Decimal("100"), shortQuantity=Decimal("0"),
                averagePrice=Decimal("10"), marketValue=Decimal("1000"),
                currentDayProfitLoss=Decimal("0"), longOpenProfitLoss=Decimal("0"),
            )
        ],
    )


def patch(monkeypatch, **overrides):
    fake = SimpleNamespace(get_accounts=lambda: [account()], get_quotes=lambda s: [])
    for k, v in overrides.items():
        setattr(fake, k, v)
    monkeypatch.setattr(mcp_server, "_get_client", lambda: fake)
    monkeypatch.setattr(mcp_server, "_policy", lambda: POLICY)


def test_server_registers_the_new_tools():
    names = {t.name for t in asyncio.run(mcp_server.server.list_tools())}
    assert {"get_drift", "run_backtest", "get_expense_analysis",
            "find_substitutes"} <= names


def test_get_drift_returns_structured_data(monkeypatch):
    patch(monkeypatch)
    result = mcp_server.get_drift()
    assert result["accounts"][0]["classes"]["equity"]["drift"] > 0


def test_get_drift_is_json_serializable(monkeypatch):
    patch(monkeypatch)
    json.dumps(mcp_server.get_drift())


def test_get_drift_redacts_account_numbers(monkeypatch):
    patch(monkeypatch)
    assert "123456789" not in json.dumps(mcp_server.get_drift())


def test_errors_are_returned_not_raised(monkeypatch):
    def boom():
        raise InvestbotError("policy missing")

    patch(monkeypatch, get_accounts=boom)
    assert "error" in mcp_server.get_drift()


def test_expense_analysis_carries_the_fossil_caveat(monkeypatch):
    patch(monkeypatch)
    monkeypatch.setattr(mcp_server, "profiles", lambda syms, **kw: [])
    assert mcp_server.get_expense_analysis()["fossil_proxy_caveat"] == FOSSIL_PROXY_CAVEAT


def test_substitutes_carries_the_fossil_caveat(monkeypatch):
    patch(monkeypatch)
    monkeypatch.setattr(mcp_server, "profiles", lambda syms, **kw: [])
    monkeypatch.setattr(mcp_server, "fetch_adjusted_closes", lambda syms, **kw: None)
    monkeypatch.setattr(mcp_server, "_find_substitutes", lambda *a, **kw: [])
    assert mcp_server.find_substitutes("VTI")["fossil_proxy_caveat"] == FOSSIL_PROXY_CAVEAT


def test_substitutes_resolves_registration_from_the_account(monkeypatch):
    patch(monkeypatch)
    monkeypatch.setattr(mcp_server, "profiles", lambda syms, **kw: [])
    monkeypatch.setattr(mcp_server, "fetch_adjusted_closes", lambda syms, **kw: None)
    monkeypatch.setattr(mcp_server, "_find_substitutes", lambda *a, **kw: [])
    assert mcp_server.find_substitutes("VTI")["registration"] == "roth"


def test_sector_exposure_tool_is_registered():
    import asyncio

    names = {t.name for t in asyncio.run(mcp_server.server.list_tools())}
    assert "get_sector_exposure" in names


def test_sector_exposure_reports_coverage_and_caveat(monkeypatch):
    from investbot.funds import FundProfile

    patch(monkeypatch)
    monkeypatch.setattr(mcp_server, "profiles", lambda syms, **kw: [
        FundProfile("VTI", 0.03, "Large Blend", {"technology": 0.30}, None)])
    result = mcp_server.get_sector_exposure()
    assert result["coverage"] == 1.0
    assert result["sectors"]["technology"] == 0.30
    assert result["fossil_proxy_caveat"]
    json.dumps(result)


def test_get_harvest_candidates_never_leaks_a_full_account_number(
    monkeypatch, tmp_path
):
    """MCP output lands in Claude transcripts."""
    from investbot.ledger import CONFIDENCE_EXACT, Ledger, Lot

    db = tmp_path / "ledger.db"
    with Ledger(db) as led:
        led.record_lots([Lot("6789", "VTI", dt.date(2026, 1, 5),
                             Decimal("100"), Decimal("20"),
                             CONFIDENCE_EXACT, "test")])
    monkeypatch.setattr("investbot.ledger.DEFAULT_LEDGER_PATH", db)
    patch(monkeypatch)

    payload = mcp_server.get_harvest_candidates()
    assert payload["candidates"], "expected a loss candidate"
    text = json.dumps(payload)
    assert "123456789" not in text


def test_get_harvest_candidates_places_no_order():
    """Subsystem 4 is reporting only."""
    import inspect

    source = inspect.getsource(mcp_server.get_harvest_candidates)
    for verb in ("execute_orders", "place_order", "session.post", "live=True"):
        assert verb not in source
