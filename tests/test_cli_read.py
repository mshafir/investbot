from decimal import Decimal
from types import SimpleNamespace

from typer.testing import CliRunner

from investbot import cli
import datetime as dt

from investbot.brokers.protocol import TradableQuote
from investbot.models import Account, Balances, Instrument, Position

runner = CliRunner()


def sample_account():
    return Account(
        account_number="123456789",
        account_type="MARGIN",
        balances=Balances(
            cashBalance=Decimal("1000"),
            liquidationValue=Decimal("10000"),
            buyingPower=Decimal("2000"),
            equity=Decimal("9000"),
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


def patch_client(monkeypatch, accounts=None, quotes=None):
    fake = SimpleNamespace(
        accounts=lambda: accounts if accounts is not None else [sample_account()],
        quotes=lambda symbols: quotes or {},
    )
    monkeypatch.setattr(cli, "_broker", lambda: fake)
    return fake


def test_positions_lists_holdings(monkeypatch):
    patch_client(monkeypatch)
    result = runner.invoke(cli.app, ["positions"])
    assert result.exit_code == 0
    assert "VTI" in result.stdout


def test_positions_never_prints_full_account_number(monkeypatch):
    patch_client(monkeypatch)
    result = runner.invoke(cli.app, ["positions"])
    assert "123456789" not in result.stdout
    assert "****6789" in result.stdout


def test_balances_shows_liquidation_value(monkeypatch):
    patch_client(monkeypatch)
    result = runner.invoke(cli.app, ["balances"])
    assert result.exit_code == 0
    assert "10,000.00" in result.stdout


def test_balances_never_prints_full_account_number(monkeypatch):
    patch_client(monkeypatch)
    assert "123456789" not in runner.invoke(cli.app, ["balances"]).stdout


def test_allocation_shows_percentages(monkeypatch):
    patch_client(monkeypatch)
    result = runner.invoke(cli.app, ["allocation"])
    assert result.exit_code == 0
    assert "VTI" in result.stdout
    assert "%" in result.stdout


def test_allocation_shows_real_schwab_asset_type(monkeypatch):
    patch_client(monkeypatch)
    result = runner.invoke(cli.app, ["allocation"])
    assert "COLLECTIVE_INVESTMENT" in result.stdout


def test_empty_portfolio_does_not_crash(monkeypatch):
    empty = Account(
        account_number="1", account_type="CASH", balances=Balances(), positions=[]
    )
    patch_client(monkeypatch, accounts=[empty])
    for command in ("positions", "allocation", "balances"):
        result = runner.invoke(cli.app, [command])
        assert result.exit_code == 0, f"{command} crashed on an empty account"


def test_quotes_command_prints_bid_and_ask(monkeypatch):
    now = dt.datetime(2026, 9, 2, 15, 0, tzinfo=dt.timezone.utc)
    patch_client(
        monkeypatch,
        quotes={"VTI": TradableQuote("VTI", Decimal("250.20"), Decimal("250.25"), now)},
    )
    result = runner.invoke(cli.app, ["quotes", "VTI", "NOPE"])
    assert result.exit_code == 0
    assert "VTI" in result.stdout and "250.25" in result.stdout and "250.20" in result.stdout
    assert "NOPE" in result.stdout and "no quote" in result.stdout
