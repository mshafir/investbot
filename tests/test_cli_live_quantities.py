"""Every command that reconciles the ledger against Schwab must sum
quantities across accounts.

`live_quantities` exists because overwriting instead of summing made a
correct ledger look stale. Three commands do that reconciliation, and the
fix reached only one of them: `gains` and `plan` each rebuilt the dict
inline, per account, and then read a name that was never bound. Both
raised NameError on every invocation.
"""
import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from investbot import cli
from investbot.ledger import CONFIDENCE_EXACT, Ledger, Lot, PositionBasis
from investbot.models import Account, Balances, Instrument, Position
from investbot.policy import AllocationPolicy, AssetClass

runner = CliRunner()

POLICY = AllocationPolicy(
    classes=(AssetClass("equity", Decimal("1.0"), ("VTI",)),),
    registrations={"6789": "taxable", "4321": "taxable"},
    cash_equivalents=frozenset(), cash_yields={},
    candidates=("VTI",), min_order_value=Decimal("50"),
)

LIVE_PRICE = Decimal("15")
STALE_PRICE = Decimal("10")
BASIS = Decimal("20")
HELD = Decimal("2871")  # 59 in one account, 2812 in the other


def account(number, quantity):
    quantity = Decimal(quantity)
    return Account(
        account_number=number, account_type="MARGIN",
        balances=Balances(cashBalance=Decimal("0"),
                          liquidationValue=quantity * LIVE_PRICE),
        positions=[Position(
            instrument=Instrument(symbol="VTI", assetType="COLLECTIVE_INVESTMENT"),
            longQuantity=quantity, shortQuantity=Decimal("0"),
            averagePrice=BASIS, marketValue=quantity * LIVE_PRICE,
            currentDayProfitLoss=Decimal("0"), longOpenProfitLoss=Decimal("0"),
        )],
    )


def patch(monkeypatch, tmp_path):
    """One symbol split across two accounts, and a ledger that agrees.

    The ledger's own market value carries a stale price. Summed, the share
    counts agree and the fresher live price wins; overwritten, they appear
    to disagree and the stale price prices the harvest instead.
    """
    db = tmp_path / "ledger.db"
    with Ledger(db) as led:
        led.record_lots([Lot("6789", "VTI", dt.date(2026, 1, 5), HELD,
                             BASIS, CONFIDENCE_EXACT, "test")])
        led.record_holdings(
            [PositionBasis(symbol="VTI", quantity=HELD, cost_basis=HELD * BASIS,
                           market_value=HELD * STALE_PRICE, reinvesting=False,
                           asset_type="COLLECTIVE_INVESTMENT")],
            account="6789", as_of=dt.date(2026, 1, 5),
        )
    monkeypatch.setattr(cli, "_client", lambda: SimpleNamespace(
        get_accounts=lambda: [account("123456789", "59"),
                              account("987654321", "2812")]))
    monkeypatch.setattr(cli, "_load_policy", lambda p: POLICY)
    return db


LIVE_LOSS = f"{(LIVE_PRICE - BASIS) * HELD:,.2f}"    # -14,355.00
STALE_LOSS = f"{(STALE_PRICE - BASIS) * HELD:,.2f}"  # -28,710.00


@pytest.mark.parametrize("command", ["harvest", "gains", "plan"])
def test_command_runs_when_a_symbol_spans_two_accounts(
    monkeypatch, tmp_path, command
):
    db = patch(monkeypatch, tmp_path)
    result = runner.invoke(cli.app, [command, "--ledger", str(db)])
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("command", ["harvest", "gains", "plan"])
def test_command_prices_against_the_summed_quantity(
    monkeypatch, tmp_path, command
):
    """The stale price is 2x the real loss. Reading only the last account's
    share count is what selects it."""
    db = patch(monkeypatch, tmp_path)
    result = runner.invoke(cli.app, [command, "--ledger", str(db)])
    assert STALE_LOSS not in result.stdout
