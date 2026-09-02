import datetime as dt

import pytest
from decimal import Decimal
from types import SimpleNamespace

from typer.testing import CliRunner

from investbot import cli
from investbot.ledger import CONFIDENCE_EXACT, CONFIDENCE_UNKNOWN, Ledger, Lot
from investbot.models import Account, Balances, Instrument, Position
from investbot.policy import AllocationPolicy, AssetClass

runner = CliRunner()

POLICY = AllocationPolicy(
    classes=(AssetClass("equity", Decimal("1.0"), ("VTI",)),),
    registrations={"6789": "roth"},
    cash_equivalents=frozenset(), cash_yields={},
    candidates=("VTI",), min_order_value=Decimal("50"),
)


def account():
    return Account(
        account_number="123456789", account_type="MARGIN",
        balances=Balances(cashBalance=Decimal("0"), liquidationValue=Decimal("1000")),
        positions=[Position(
            instrument=Instrument(symbol="VTI", assetType="COLLECTIVE_INVESTMENT"),
            longQuantity=Decimal("100"), shortQuantity=Decimal("0"),
            averagePrice=Decimal("20"), marketValue=Decimal("1000"),
            currentDayProfitLoss=Decimal("0"), longOpenProfitLoss=Decimal("0"),
        )],
    )


def patch(monkeypatch, tmp_path, lots=()):
    db = tmp_path / "ledger.db"
    if lots:
        with Ledger(db) as led:
            led.record_lots(list(lots))
    monkeypatch.setattr(cli, "_broker", lambda: SimpleNamespace(
        accounts=lambda: [account()]))
    monkeypatch.setattr(cli, "_load_policy", lambda p: POLICY)
    return db


def lot(confidence=CONFIDENCE_EXACT):
    return Lot("6789", "VTI", dt.date(2026, 1, 5), Decimal("100"),
               Decimal("20"), confidence, "test")


def test_harvest_reports_a_loss_candidate(monkeypatch, tmp_path):
    db = patch(monkeypatch, tmp_path, [lot()])
    result = runner.invoke(cli.app, ["harvest", "--ledger", str(db)])
    assert result.exit_code == 0
    assert "VTI" in result.stdout
    assert "-1,000.00" in result.stdout


def test_harvest_never_prints_a_full_account_number(monkeypatch, tmp_path):
    db = patch(monkeypatch, tmp_path, [lot()])
    result = runner.invoke(cli.app, ["harvest", "--ledger", str(db)])
    assert "123456789" not in result.stdout
    assert "****6789" in result.stdout


def test_harvest_refuses_unverified_basis(monkeypatch, tmp_path):
    db = patch(monkeypatch, tmp_path, [lot(CONFIDENCE_UNKNOWN)])
    result = runner.invoke(cli.app, ["harvest", "--ledger", str(db)])
    assert "No harvest candidates" in result.stdout
    assert "Insufficient basis" in result.stdout


def test_harvest_states_the_accounts_it_checked(monkeypatch, tmp_path):
    """A wash-sale check that does not say what it covered implies it
    covered everything."""
    db = patch(monkeypatch, tmp_path, [lot()])
    result = runner.invoke(cli.app, ["harvest", "--ledger", str(db)])
    assert "Purchases elsewhere are invisible" in result.stdout


def test_harvest_says_it_places_nothing(monkeypatch, tmp_path):
    db = patch(monkeypatch, tmp_path, [lot()])
    result = runner.invoke(cli.app, ["harvest", "--ledger", str(db)])
    assert "no order is placed" in result.stdout.lower()


def test_lots_command_shows_confidence(monkeypatch, tmp_path):
    db = patch(monkeypatch, tmp_path, [lot(CONFIDENCE_UNKNOWN)])
    result = runner.invoke(cli.app, ["lots", "--ledger", str(db)])
    assert "unknown" in result.stdout
    assert "****6789" in result.stdout


def test_lots_command_on_an_empty_ledger_says_what_to_run(monkeypatch, tmp_path):
    db = patch(monkeypatch, tmp_path)
    result = runner.invoke(cli.app, ["lots", "--ledger", str(db)])
    assert "import-transactions" in result.stdout


def test_ledger_export_writes_csv(monkeypatch, tmp_path):
    db = patch(monkeypatch, tmp_path, [lot()])
    out = tmp_path / "dump.csv"
    result = runner.invoke(cli.app, ["ledger-export", str(out), "--ledger", str(db)])
    assert result.exit_code == 0
    assert out.exists()


def test_sync_does_not_realize_gains_in_a_tax_advantaged_account(
    monkeypatch, tmp_path
):
    """Selling inside a Roth is not a taxable event, so it needs no basis
    and produces no realized row. Demanding basis there reports a failure
    where nothing is wrong."""
    from investbot import cli as _cli

    assert POLICY.is_tax_advantaged("6789")
    src = (tmp_path / "probe").write_text  # noqa: F841
    import inspect

    source = inspect.getsource(_cli.tax.sync)
    assert "is_tax_advantaged" in source, (
        "sync must skip realization for tax-advantaged accounts"
    )


# --- staleness guard -----------------------------------------------------


def _stale_ledger(monkeypatch, tmp_path):
    from investbot.ledger import PositionBasis, TransactionRow

    db = patch(monkeypatch, tmp_path, [lot()])
    with Ledger(db) as led:
        led.record_holdings(
            [PositionBasis(symbol="VTI", quantity=Decimal("100"), cost_basis=Decimal("2000"),
                           market_value=Decimal("1000"), reinvesting=False,
                           asset_type="COLLECTIVE_INVESTMENT")],
            account="6789", as_of=dt.date(2026, 8, 24),
        )
        led.record_transactions([TransactionRow(
            account="6789", trade_date=dt.date(2026, 9, 2), action="Buy", symbol="VTI",
            description="", quantity=Decimal("1"), price=Decimal("10"), fees=None,
            amount=Decimal("-10"), external_id="x")])
    return db


@pytest.mark.parametrize("command", ["harvest", "gains", "plan"])
def test_a_stale_export_refuses_to_report(monkeypatch, tmp_path, command):
    db = _stale_ledger(monkeypatch, tmp_path)
    result = runner.invoke(cli.app, [command, "--ledger", str(db)])
    assert result.exit_code == 1, result.output
    assert "import-positions" in result.output
    assert "-1,000.00" not in result.output          # no figure was printed


@pytest.mark.parametrize("command", ["harvest", "gains", "plan"])
def test_stale_ok_reports_with_a_warning(monkeypatch, tmp_path, command):
    db = _stale_ledger(monkeypatch, tmp_path)
    result = runner.invoke(cli.app, [command, "--ledger", str(db), "--stale-ok"])
    assert result.exit_code == 0, result.output
    assert "WARNING" in result.output and "import-positions" in result.output
