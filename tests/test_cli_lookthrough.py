"""CLI rendering for look-through. No network: holdings are injected."""
import datetime as dt

from typer.testing import CliRunner

from investbot import cli
from investbot.edgar import FundHoldings, Holding

runner = CliRunner()


def holding(name, cusip, pct, country="US"):
    return Holding(
        name=name, cusip=cusip, isin=None, lei=None, value_usd=100.0,
        pct_value=pct, asset_cat="EC", issuer_cat="CORP", country=country,
    )


FUNDS = {
    "SUSL": FundHoldings(
        symbol="SUSL", series_id="S1", report_period=dt.date(2026, 6, 30),
        holdings=(holding("Alpha Industries, Inc.", "111111101", 60.0),
                  holding("Beta Holdings PLC", "222222101", 40.0, "IE")),
    ),
    "ESML": FundHoldings(
        symbol="ESML", series_id="S2", report_period=dt.date(2026, 3, 31),
        holdings=(holding("Alpha Industries, Inc.", "111111101", 50.0),
                  holding("Gamma Corp", "333333101", 50.0)),
    ),
}


class _FakePolicy:
    single_asset: dict = {}


def _patch(monkeypatch, *, weights=None, funds=None, reasons=None):
    monkeypatch.setattr(
        cli.lookthrough, "_portfolio_weights",
        lambda policy: (weights or {"SUSL": 0.6, "ESML": 0.4}, {}),
    )
    monkeypatch.setattr(
        cli.lookthrough, "_resolve_holdings",
        lambda symbols: (FUNDS if funds is None else funds, reasons or {}),
    )
    monkeypatch.setattr(cli, "_load_policy", lambda path: _FakePolicy())


def test_lookthrough_reports_true_issuer_weights(monkeypatch):
    _patch(monkeypatch)
    result = runner.invoke(cli.app, ["lookthrough"])
    assert result.exit_code == 0
    # Alpha: 0.6*0.6 + 0.4*0.5 = 0.56
    assert "Alpha Industries, Inc." in result.stdout
    assert "56.00%" in result.stdout


def test_lookthrough_names_the_contributing_funds(monkeypatch):
    _patch(monkeypatch)
    result = runner.invoke(cli.app, ["lookthrough"])
    assert "ESML, SUSL" in result.stdout or "SUSL, ESML" in result.stdout


def test_lookthrough_prints_coverage_and_the_oldest_filing(monkeypatch):
    _patch(monkeypatch)
    result = runner.invoke(cli.app, ["lookthrough"])
    assert "2026-03-31" in result.stdout
    assert "100.0%" in result.stdout


def test_lookthrough_names_unresolved_symbols_with_their_reason(monkeypatch):
    _patch(
        monkeypatch,
        weights={"SUSL": 0.6, "ETHO": 0.4},
        funds={"SUSL": FUNDS["SUSL"]},
        reasons={"ETHO": "not listed in the SEC fund ticker index"},
    )
    result = runner.invoke(cli.app, ["lookthrough"])
    assert "ETHO" in result.stdout
    assert "not listed in the SEC fund ticker index" in result.stdout


def test_lookthrough_reports_effective_n(monkeypatch):
    _patch(monkeypatch)
    result = runner.invoke(cli.app, ["lookthrough"])
    assert "Effective" in result.stdout


def test_overlap_prints_every_pair_and_the_caveat(monkeypatch):
    _patch(monkeypatch)
    result = runner.invoke(cli.app, ["overlap"])
    assert result.exit_code == 0
    assert "ESML" in result.stdout and "SUSL" in result.stdout
    assert "substantially identical" in result.stdout


def test_overlap_with_nothing_resolved_says_so(monkeypatch):
    _patch(monkeypatch, funds={})
    result = runner.invoke(cli.app, ["overlap"])
    assert result.exit_code == 0
    assert "No fund holdings" in result.stdout
