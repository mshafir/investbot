"""Two ways the lot ledger double-counted shares, both found on 2026-12-09.

1. `import-positions` with PARTIAL lot coverage. `sync` had recorded lot
   basis for a recent buy (FXF 31 shares); the positions export restated the
   whole holding (137 shares); the import added a 137-share position record
   beside the 31-share lot, and `sync` reported 168 against a live 137.
   Same for GLDM, ESML and SUSL.

2. `sync` realizing a position that disappeared. It summed EVERY recorded
   sale of the symbol -- including an August harvest already baked into the
   lots by a later import -- and then refused: "cannot realize 753 NUKZ: the
   ledger holds basis for only 368".
"""
import datetime as dt
from datetime import date
from decimal import Decimal

from typer.testing import CliRunner

from investbot import cli
from investbot.brokers.fake import FakeBroker
from investbot.brokers.protocol import Trade
from investbot.ledger import (
    CONFIDENCE_EXACT,
    GRANULARITY_LOT,
    GRANULARITY_POSITION,
    Ledger,
    Lot,
    TransactionRow,
)
from investbot.models import Account, AccountRef, Balances, Instrument, Position
from investbot.policy import AllocationPolicy, AssetClass

runner = CliRunner()
REF = AccountRef(accountNumber="123456789", hashValue="HASH")

PRE = '"Positions for account Individual ...789 as of 03:12 PM ET, 2026/12/09"'
HDR = ('"Symbol","Description","% of Acct (% of Account)","Price",'
       '"Qty (Quantity)","Mkt Val (Market Value)","Cost Basis",'
       '"Day Chng $ (Day Change $)","Gain % (Gain/Loss %)","Gain $ (Gain/Loss $)",'
       '"Ratings","Reinvest?","Reinvest Capital Gains?","Asset Type",')
# 1,000 shares, $20,000 total basis.
ICLN = ('"ICLN","ISHARES GLOBAL CLEAN ENERGY ETF","1.76%","17.59","1,000",'
        '"$17,590.00","$20,000.00","-$40.00","-12.05%","-$2,410.00","--","No",'
        '"N/A","ETFs & Closed End Funds",')


def _account(*held: tuple[str, str]) -> Account:
    return Account(
        account_number="123456789", account_type="MARGIN",
        balances=Balances(cashBalance=Decimal("0"), liquidationValue=Decimal("0")),
        positions=[
            Position(instrument=Instrument(symbol=s, assetType="COLLECTIVE_INVESTMENT"),
                     longQuantity=Decimal(q))
            for s, q in held
        ],
    )


def _lot(symbol: str, qty: str, cost: str, opened: date) -> Lot:
    return Lot(account="6789", symbol=symbol, open_date=opened,
               quantity=Decimal(qty), cost_per_share=Decimal(cost),
               confidence=CONFIDENCE_EXACT, source="sync",
               granularity=GRANULARITY_LOT)


def _import_positions(monkeypatch, tmp_path, db):
    path = tmp_path / "positions.csv"
    path.write_text("\n".join((PRE, "", HDR, ICLN)) + "\n")
    broker = FakeBroker(accounts=[_account(("ICLN", "1000"))], refs=[REF])
    monkeypatch.setattr(cli, "_broker", lambda: broker)
    return runner.invoke(cli.app, ["import-positions", str(path),
                                   "--account", "6789", "--ledger", str(db)])


# --- 1. import-positions with partial lot coverage ---------------------------


def test_partial_lot_coverage_is_completed_not_doubled(monkeypatch, tmp_path):
    """A 200-share sync lot plus an export restating all 1,000: the ledger
    must hold 1,000 shares and the export's $20,000 basis -- not 1,200."""
    db = tmp_path / "l.db"
    with Ledger(db) as led:
        led.record_lots([_lot("ICLN", "200", "15", date(2026, 11, 24))])

    result = _import_positions(monkeypatch, tmp_path, db)

    assert result.exit_code == 0, result.output
    with Ledger(db) as led:
        lots = led.lots("ICLN")
    assert sum(lo.quantity for lo in lots) == Decimal("1000")
    assert sum(lo.quantity * lo.cost_per_share for lo in lots) == Decimal("20000")


def test_a_fully_covered_holding_drops_its_old_position_record(
    monkeypatch, tmp_path
):
    """Found 2026-12-10 on VSGX. The first import completed 108 lot shares
    with a 44-share position record (today's buy); `sync` then recorded that
    buy as a 44-share lot. Re-importing, the lots now cover the holding
    exactly, so the row is skipped -- but the stale 44-share position record
    stayed, and the ledger read 196 against a live 152."""
    db = tmp_path / "l.db"
    with Ledger(db) as led:
        led.record_lots([
            _lot("ICLN", "800", "20", date(2026, 9, 2)),
            _lot("ICLN", "200", "20", date(2026, 12, 10)),
            Lot(account="6789", symbol="ICLN", open_date=None,
                quantity=Decimal("200"), cost_per_share=Decimal("20"),
                confidence=CONFIDENCE_EXACT, source="positions_export",
                granularity=GRANULARITY_POSITION),
        ])

    result = _import_positions(monkeypatch, tmp_path, db)

    assert result.exit_code == 0, result.output
    with Ledger(db) as led:
        lots = led.lots("ICLN")
    assert sum(lo.quantity for lo in lots) == Decimal("1000")
    assert all(lo.granularity == GRANULARITY_LOT for lo in lots)


def test_the_known_lot_keeps_its_open_date(monkeypatch, tmp_path):
    """The recent lot's holding period is the part position-level basis
    cannot supply; completing the holding must not throw it away."""
    db = tmp_path / "l.db"
    with Ledger(db) as led:
        led.record_lots([_lot("ICLN", "200", "15", date(2026, 11, 24))])

    _import_positions(monkeypatch, tmp_path, db)

    with Ledger(db) as led:
        lots = led.lots("ICLN")
    dated = [lo for lo in lots if lo.granularity == GRANULARITY_LOT]
    assert [(lo.open_date, lo.quantity) for lo in dated] == [
        (date(2026, 11, 24), Decimal("200"))
    ]
    (rest,) = [lo for lo in lots if lo.granularity == GRANULARITY_POSITION]
    assert rest.quantity == Decimal("800")


def test_lots_the_export_contradicts_are_superseded(monkeypatch, tmp_path):
    """Lot records claiming MORE shares than the export restates cannot be
    completed; the export is the newer truth and replaces them."""
    db = tmp_path / "l.db"
    with Ledger(db) as led:
        led.record_lots([_lot("ICLN", "1200", "15", date(2026, 11, 24))])

    _import_positions(monkeypatch, tmp_path, db)

    with Ledger(db) as led:
        lots = led.lots("ICLN")
    assert sum(lo.quantity for lo in lots) == Decimal("1000")
    assert sum(lo.quantity * lo.cost_per_share for lo in lots) == Decimal("20000")


# --- 2. sync realizing a disappeared position ---------------------------------

POLICY = AllocationPolicy(
    classes=(AssetClass("equity", Decimal("1.0"), ("NUKZ",)),),
    registrations={"6789": "taxable"}, cash_equivalents=frozenset(),
    cash_yields={}, candidates=("NUKZ",), min_order_value=Decimal("50"),
)


def test_a_sale_already_reflected_in_the_lots_is_not_realized_again(
    monkeypatch, tmp_path
):
    """An August sale of 385 was baked into the lots by a later import
    (marked applied). Today's sale of the remaining 368 is the only one to
    realize; summing both asked for 753 shares of basis that never existed."""
    db = tmp_path / "l.db"
    today = dt.date.today()
    august = TransactionRow(
        account="6789", trade_date=today - dt.timedelta(days=50), action="Sell",
        symbol="NUKZ", description="NUKZ", quantity=Decimal("385"),
        price=Decimal("60"), fees=None, amount=Decimal("23100"),
        external_id="aug",
    )
    with Ledger(db) as led:
        led.record_transactions([august])
        led.mark_all_applied({"NUKZ"})
        led.record_lots([_lot("NUKZ", "368", "72.70", date(2026, 3, 1))])

    sale = Trade(external_id="dec", symbol="NUKZ", description="NUKZ",
                 side="Sell", quantity=Decimal("368"), price=Decimal("54.70"),
                 fees=Decimal("0"), amount=Decimal("20129.60"), trade_date=today)
    broker = FakeBroker(accounts=[_account()], refs=[REF], trades=[sale])
    monkeypatch.setattr(cli, "_broker", lambda: broker)
    monkeypatch.setattr(cli, "_load_policy", lambda p: POLICY)

    result = runner.invoke(cli.app, ["sync", "--ledger", str(db),
                                     "--orders", str(tmp_path / "none.toml")])

    assert result.exit_code == 0, result.output
    assert "cannot realize" not in result.output
    with Ledger(db) as led:
        assert led.lots("NUKZ") == []
        realized = led.realized()
    total = sum(r.quantity for r in realized if r.symbol == "NUKZ")
    assert total == Decimal("368")


def test_lots_lists_a_position_record_with_no_open_date(monkeypatch, tmp_path):
    """`investbot lots` crashed on .isoformat() of a position-granularity
    record, which carries no open date (found 2026-12-10)."""
    db = tmp_path / "l.db"
    with Ledger(db) as led:
        led.record_lots([Lot(
            account="6789", symbol="ICLN", open_date=None,
            quantity=Decimal("1000"), cost_per_share=Decimal("20"),
            confidence=CONFIDENCE_EXACT, source="positions_export",
            granularity=GRANULARITY_POSITION,
        )])
    monkeypatch.setattr(cli, "_broker", lambda: FakeBroker(accounts=[], refs=[]))

    result = runner.invoke(cli.app, ["lots", "ICLN", "--ledger", str(db)])

    assert result.exit_code == 0, result.output
    assert "ICLN" in result.output and "20,000.00" in result.output
