"""Placements outlive the process and the day. The broker's order list is
the same-day duplicate check; this table is the multi-day one, and the
record the reconciliation step settles against."""
import datetime as dt
import sqlite3
from decimal import Decimal

import pytest

from investbot.errors import ParseError
from investbot.ledger import Ledger, PlacementRow

NOW = dt.datetime(2026, 9, 2, 17, 4, tzinfo=dt.timezone.utc)


def row(**kw):
    base = dict(run_id="abc", account="6789", symbol="TIP", side="BUY", shares=3,
                limit_price=Decimal("106.83"), order_id=1007, placed_at=NOW,
                status="PLACED", settled_at=None)
    return PlacementRow(**{**base, **kw})


def test_a_placement_round_trips_with_money_as_decimal(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        led.record_placement(row())
        (got,) = led.unsettled_placements()
    assert got == row()
    assert isinstance(got.limit_price, Decimal) and got.placed_at == NOW


def test_placement_money_is_stored_as_text_not_real(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        types = {c["name"]: c["type"] for c in led.describe("placements")}
    assert types["limit_price"] == "TEXT"
    assert "REAL" not in types.values()


def test_settling_removes_it_from_the_unsettled_set(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        led.record_placement(row())
        assert led.settle_placement(1007, status="FILLED", settled_at=NOW + dt.timedelta(days=1))
        assert led.unsettled_placements() == []
        (all_,) = led.placements()
    assert all_.status == "FILLED" and all_.settled_at == NOW + dt.timedelta(days=1)


def test_settling_an_unknown_order_is_false_not_an_error(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        assert led.settle_placement(999, status="FILLED", settled_at=NOW) is False


def test_a_placement_without_an_order_id_stays_unsettled_by_id(tmp_path):
    """Schwab returns the id only in a header; a broker that returned none
    leaves a row that only a person can settle."""
    with Ledger(tmp_path / "l.db") as led:
        led.record_placement(row(order_id=None))
        (got,) = led.unsettled_placements()
    assert got.order_id is None


def test_a_full_account_number_is_refused_at_write_time(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        with pytest.raises(ParseError):
            led.record_placement(row(account="123456789"))


def test_the_columns_are_added_to_an_older_ledger(tmp_path):
    """CREATE TABLE IF NOT EXISTS never alters an existing table."""
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript("CREATE TABLE placements (run_id TEXT);")
    conn.close()
    with Ledger(db) as led:
        led.record_placement(row())      # must not raise on a missing column
        assert len(led.unsettled_placements()) == 1


def test_unsettled_are_oldest_first(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        led.record_placement(row(order_id=2, placed_at=NOW))
        led.record_placement(row(order_id=1, placed_at=NOW - dt.timedelta(days=1)))
        assert [p.order_id for p in led.unsettled_placements()] == [1, 2]
