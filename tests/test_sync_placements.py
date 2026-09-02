"""sync settles placements against the broker's order record and clears
them from orders.toml, so the file empties itself instead of by procedure."""
import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

from typer.testing import CliRunner

from investbot import cli
from investbot.brokers.fake import FakeBroker
from investbot.brokers.protocol import OrderRecord
from investbot.ledger import Ledger, PlacementRow
from investbot.models import Account, AccountRef, Balances
from investbot.orderfile import parse_orders
from investbot.policy import AllocationPolicy, AssetClass
from investbot.sync import settle_placements

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 9, 2, 17, 4, tzinfo=UTC)
PLACED = PlacementRow("r", "6789", "VSGX", "BUY", 108, Decimal("82.85"), 7, NOW, "PLACED", None)


def rec(status="FILLED", order_id=7, entered=NOW.date()):
    return OrderRecord(order_id, "VSGX", "BUY", Decimal("108"), status, entered)


def test_a_filled_order_whose_date_has_passed_settles():
    today = NOW.date() + dt.timedelta(days=1)
    assert settle_placements([PLACED], [rec()], today=today) == [(PLACED, "FILLED")]


def test_a_fill_from_today_does_not_settle_yet():
    """It could still be partially reversed; wait for the date to pass."""
    assert settle_placements([PLACED], [rec()], today=NOW.date()) == []


def test_a_dead_order_settles_with_its_dead_status():
    for status in ("CANCELED", "REJECTED", "EXPIRED", "REPLACED"):
        assert settle_placements([PLACED], [rec(status=status)], today=NOW.date()) == [
            (PLACED, status)
        ]


def test_a_working_order_stays_unsettled():
    assert settle_placements([PLACED], [rec(status="WORKING")],
                             today=NOW.date() + dt.timedelta(days=5)) == []


def test_an_order_the_broker_does_not_know_stays_unsettled():
    assert settle_placements([PLACED], [], today=NOW.date() + dt.timedelta(days=1)) == []


def test_a_placement_without_an_id_is_never_settled_automatically():
    no_id = PlacementRow("r", "6789", "VSGX", "BUY", 108, Decimal("82.85"), None, NOW, "PLACED", None)
    assert settle_placements([no_id], [rec()], today=NOW.date() + dt.timedelta(days=1)) == []


# --- the command ------------------------------------------------------------

runner = CliRunner()
POLICY = AllocationPolicy(
    classes=(AssetClass("equity", Decimal("1.0"), ("VSGX",)),),
    registrations={"6789": "taxable"}, cash_equivalents=frozenset(), cash_yields={},
    candidates=("VSGX",), min_order_value=Decimal("50"),
)
REF = AccountRef(accountNumber="123456789", hashValue="HASH")
ACCOUNT = Account(account_number="123456789", account_type="MARGIN",
                  balances=Balances(cashBalance=Decimal("0"), liquidationValue=Decimal("0")),
                  positions=[])
ORDERS = '''# keep me
[[order]]
symbol   = "VSGX"
side     = "BUY"
notional = "9000"
'''


def _setup(monkeypatch, tmp_path, records):
    db = tmp_path / "l.db"
    yesterday = dt.datetime.now(UTC) - dt.timedelta(days=1)
    with Ledger(db) as led:
        led.record_placement(PlacementRow("r", "6789", "VSGX", "BUY", 108, Decimal("82.85"),
                                          7, yesterday, "PLACED", None))
    orders = tmp_path / "orders.toml"
    orders.write_text(ORDERS)
    broker = FakeBroker(accounts=[ACCOUNT], refs=[REF], orders=records)
    monkeypatch.setattr(cli, "_broker", lambda: broker)
    monkeypatch.setattr(cli, "_load_policy", lambda p: POLICY)
    return db, orders


def test_sync_settles_a_fill_and_clears_it_from_the_orders_file(monkeypatch, tmp_path):
    yesterday = (dt.datetime.now(UTC) - dt.timedelta(days=1)).date()
    db, orders = _setup(monkeypatch, tmp_path, [
        OrderRecord(7, "VSGX", "BUY", Decimal("108"), "FILLED", yesterday)])
    result = runner.invoke(cli.app, ["sync", "--ledger", str(db), "--orders", str(orders)])
    assert result.exit_code == 0, result.output
    with Ledger(db) as led:
        assert led.unsettled_placements() == []
        (p,) = led.placements()
    assert p.status == "FILLED"
    assert parse_orders(orders.read_text()) == []
    assert "# keep me" in orders.read_text()
    assert "settled" in result.output and "removed from" in result.output


def test_sync_leaves_an_unknown_placement_and_the_file_alone(monkeypatch, tmp_path):
    db, orders = _setup(monkeypatch, tmp_path, [])
    result = runner.invoke(cli.app, ["sync", "--ledger", str(db), "--orders", str(orders)])
    assert result.exit_code == 0, result.output
    with Ledger(db) as led:
        assert len(led.unsettled_placements()) == 1
    assert orders.read_text() == ORDERS
    assert "unsettled" in result.output.lower()


def test_sync_with_no_orders_file_still_settles(monkeypatch, tmp_path):
    yesterday = (dt.datetime.now(UTC) - dt.timedelta(days=1)).date()
    db, orders = _setup(monkeypatch, tmp_path, [
        OrderRecord(7, "VSGX", "BUY", Decimal("108"), "FILLED", yesterday)])
    orders.unlink()
    result = runner.invoke(cli.app, ["sync", "--ledger", str(db), "--orders", str(orders)])
    assert result.exit_code == 0, result.output
    with Ledger(db) as led:
        assert led.unsettled_placements() == []
