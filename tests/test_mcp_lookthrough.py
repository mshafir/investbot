"""MCP look-through tools. Read-only, and never network-bound in tests."""
import datetime as dt

from investbot import mcp_server
from investbot.edgar import FundHoldings, Holding


def _fund(symbol, pairs, period=dt.date(2026, 6, 30)):
    return FundHoldings(
        symbol=symbol, series_id=f"S_{symbol}", report_period=period,
        holdings=tuple(
            Holding(name=f"Issuer {c}", cusip=c, isin=None, lei=None,
                    value_usd=100.0, pct_value=p, asset_cat="EC",
                    issuer_cat="CORP", country="US")
            for c, p in pairs
        ),
    )


FUNDS = {
    "SUSL": _fund("SUSL", [("111111101", 60.0), ("222222101", 40.0)]),
    "ESML": _fund("ESML", [("111111101", 50.0), ("333333101", 50.0)],
                  period=dt.date(2026, 3, 31)),
}


def _patch(monkeypatch, funds=FUNDS, reasons=None):
    monkeypatch.setattr(
        mcp_server, "_weights_and_policy",
        lambda: ({"SUSL": 0.6, "ESML": 0.4}, {}),
    )
    monkeypatch.setattr(
        mcp_server, "_resolve_holdings", lambda symbols: (funds, reasons or {})
    )


def test_get_lookthrough_returns_issuers_and_coverage(monkeypatch):
    _patch(monkeypatch)
    result = mcp_server.get_lookthrough()
    assert result["effective_n"] > 0
    assert result["coverage"]["resolved_fraction"] == 1.0
    assert result["issuers"][0]["weight"] > 0
    assert result["issuers"][0]["via"]


def test_get_lookthrough_reports_the_oldest_filing(monkeypatch):
    _patch(monkeypatch)
    result = mcp_server.get_lookthrough()
    assert result["coverage"]["oldest_period"] == "2026-03-31"


def test_get_lookthrough_names_unresolved_symbols(monkeypatch):
    _patch(monkeypatch, funds={"SUSL": FUNDS["SUSL"]},
           reasons={"ESML": "not listed"})
    result = mcp_server.get_lookthrough()
    assert result["coverage"]["unresolved"] == [
        {"symbol": "ESML", "reason": "not listed"}
    ]


def test_get_overlap_returns_pairs_with_the_caveat(monkeypatch):
    _patch(monkeypatch)
    result = mcp_server.get_overlap()
    assert result["pairs"]
    assert "substantially identical" in result["substantial_identity_caveat"]


def test_tools_expose_no_write_parameter():
    """Mirrors the live=True guard: MCP surfaces are read-only."""
    import inspect

    for tool in (mcp_server.get_lookthrough, mcp_server.get_overlap):
        assert inspect.signature(tool).parameters == {}
