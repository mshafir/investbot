"""`import-lots` replaces a holding's lots with the export's complete list.

A lot-details export lists every open lot of one holding. Recording it
alongside lots `sync` already built for the same holding double-counted
them: the sync lot carried quantity "61.0" and the export's "61", so the
natural keys differed and both survived. `harvest` then summed 580 GRID
shares against a live position of 519, while the import printed
"Reconciles" because it checked the export's total, not the ledger's.
"""
from datetime import date
from decimal import Decimal

from typer.testing import CliRunner

from investbot import cli
from investbot.brokers.fake import FakeBroker
from investbot.ledger import (
    CONFIDENCE_EXACT,
    GRANULARITY_LOT,
    Ledger,
    Lot,
)
from investbot.models import Account, AccountRef, Balances, Instrument, Position

runner = CliRunner()

TITLE = '"XLK Lot Details for  ...789 as of 03:24 PM ET, 08/23/2026","",""'
HDR = ('"Open Date","Quantity","Price","Cost/Share","Market Value",'
       '"Cost Basis","Gain/Loss ($)","Gain/Loss (%)","Holding Period"')
SHORT = ('"05/05/2026","250","$183.00","$165.00","$45750.00","$41250.00",'
         '"$4500.00","10.91%","Short Term"')
LONG = ('"08/04/2025","200","$183.00","$130.00","$36600.00","$26000.00",'
        '"$10600.00","40.77%","Long Term"')

REF = AccountRef(accountNumber="123456789", hashValue="HASH")


def _account(live_qty: str) -> Account:
    return Account(
        account_number="123456789",
        account_type="MARGIN",
        balances=Balances(cashBalance=Decimal("0"), liquidationValue=Decimal("0")),
        positions=[
            Position(
                instrument=Instrument(symbol="XLK", assetType="COLLECTIVE_INVESTMENT"),
                longQuantity=Decimal(live_qty),
            )
        ],
    )


def _export(tmp_path, *lines):
    path = tmp_path / "Lot-Details.csv"
    path.write_text("\n".join((TITLE, "", HDR, *lines)) + "\n")
    return path


def _sync_lot(qty: str) -> Lot:
    """A lot as `sync` builds it from API JSON: Decimal("250.0"), not "250"."""
    return Lot(
        account="6789", symbol="XLK", open_date=date(2026, 5, 5),
        quantity=Decimal(qty), cost_per_share=Decimal("165.00"),
        confidence=CONFIDENCE_EXACT, source="sync", granularity=GRANULARITY_LOT,
    )


def _run(monkeypatch, tmp_path, db, live_qty, *lines):
    broker = FakeBroker(accounts=[_account(live_qty)], refs=[REF])
    monkeypatch.setattr(cli, "_broker", lambda: broker)
    return runner.invoke(
        cli.app,
        ["import-lots", str(_export(tmp_path, *lines)),
         "--account", "6789", "--ledger", str(db)],
    )


def test_a_lot_sync_already_recorded_is_not_counted_twice(monkeypatch, tmp_path):
    db = tmp_path / "l.db"
    with Ledger(db) as led:
        led.record_lots([_sync_lot("250.0")])

    result = _run(monkeypatch, tmp_path, db, "450", SHORT, LONG)

    assert result.exit_code == 0, result.output
    with Ledger(db) as led:
        lots = led.lots("XLK")
    assert sum(lot.quantity for lot in lots) == Decimal("450")
    assert len(lots) == 2


def test_lots_of_other_holdings_are_untouched(monkeypatch, tmp_path):
    db = tmp_path / "l.db"
    other = Lot(
        account="6789", symbol="VTI", open_date=date(2026, 1, 2),
        quantity=Decimal("10"), cost_per_share=Decimal("200"),
        confidence=CONFIDENCE_EXACT, source="sync", granularity=GRANULARITY_LOT,
    )
    with Ledger(db) as led:
        led.record_lots([other])

    _run(monkeypatch, tmp_path, db, "450", SHORT, LONG)

    with Ledger(db) as led:
        assert [lot.quantity for lot in led.lots("VTI")] == [Decimal("10")]


def test_the_reconcile_line_reports_the_ledger_not_the_export(monkeypatch, tmp_path):
    """The export can agree with Schwab while the ledger does not. The line
    that says "Reconciles" must be about what the ledger now holds."""
    db = tmp_path / "l.db"
    result = _run(monkeypatch, tmp_path, db, "500", SHORT, LONG)

    assert "Reconciles" not in result.output
    assert "WARNING" in result.output
