from datetime import date
from decimal import Decimal

import pytest

from investbot.errors import ParseError
from investbot.ledger import CONFIDENCE_EXACT, Ledger, Lot, TransactionRow


def txn(symbol="ICLN", day=5, action="Buy", quantity="1000",
        amount="-20000.00", account="6789"):
    return TransactionRow(
        account=account,
        trade_date=date(2026, 5, day),
        action=action,
        symbol=symbol,
        description="ISHARES GLOBAL CLEAN ENERGY ETF",
        quantity=Decimal(quantity),
        price=Decimal("20.00"),
        fees=None,
        amount=Decimal(amount),
    )


def lot(symbol="ICLN", quantity="1000", cost="20.00", confidence=CONFIDENCE_EXACT):
    return Lot(
        account="6789",
        symbol=symbol,
        open_date=date(2026, 5, 5),
        quantity=Decimal(quantity),
        cost_per_share=Decimal(cost),
        confidence=confidence,
        source="transactions",
    )


@pytest.fixture
def ledger(tmp_path):
    with Ledger(tmp_path / "ledger.db") as led:
        yield led


def test_transactions_round_trip(ledger):
    ledger.record_transactions([txn()])
    (got,) = ledger.transactions()
    assert got == txn()


def test_money_survives_the_database_as_decimal(ledger):
    """SQLite REAL would silently make this a float. Every money column is
    TEXT for exactly this reason."""
    row = txn(quantity="1000.1234", amount="-0.1")
    ledger.record_transactions([row])
    (got,) = ledger.transactions()
    assert got.quantity == Decimal("1000.1234")
    assert got.amount == Decimal("-0.1")
    assert isinstance(got.amount, Decimal)
    assert got.amount + Decimal("0.2") == Decimal("0.1")


def test_no_money_column_is_declared_real(ledger):
    """A REAL column is a float column. The Decimal rule does not stop at
    the database boundary."""
    for table in ("transactions", "lots"):
        for column in ledger.describe(table):
            assert column["type"] != "REAL", f"{table}.{column['name']} is REAL"


def test_reimporting_the_same_rows_inserts_nothing_new(ledger):
    rows = [txn(), txn(symbol="GRID", day=4)]
    assert ledger.record_transactions(rows) == 2
    assert ledger.record_transactions(rows) == 0
    assert len(ledger.transactions()) == 2


def test_overlapping_exports_merge_without_duplicating(ledger):
    """Re-downloading a wider date range must not double-count."""
    ledger.record_transactions([txn(day=5), txn(day=6)])
    added = ledger.record_transactions([txn(day=6), txn(day=7), txn(day=8)])
    assert added == 2
    assert len(ledger.transactions()) == 4


def test_genuinely_repeated_same_day_rows_are_both_kept(ledger):
    """Two identical reinvestments on one day are two events, not a
    duplicate import."""
    assert ledger.record_transactions([txn(), txn()]) == 2


def test_full_account_numbers_are_refused(ledger):
    """The ledger is a file on disk that gets read back into transcripts."""
    with pytest.raises(ParseError, match="last-4"):
        ledger.record_transactions([TransactionRow(
            account="53986789",
            trade_date=date(2026, 5, 5),
            action="Buy",
            symbol="ICLN",
            description="",
            quantity=Decimal("1"),
            price=Decimal("1"),
            fees=None,
            amount=Decimal("-1"),
        )])


def test_lots_round_trip_and_filter_by_symbol(ledger):
    ledger.record_lots([lot(), lot(symbol="GRID", quantity="400", cost="190.00")])
    assert {le.symbol for le in ledger.lots()} == {"ICLN", "GRID"}
    assert [le.symbol for le in ledger.lots(symbol="ICLN")] == ["ICLN"]


def test_unknown_confidence_is_refused(ledger):
    with pytest.raises(ParseError, match="confidence"):
        ledger.record_lots([lot(confidence="probably-fine")])


def test_acquisitions_feed_the_washsale_engine(ledger):
    """Buys and reinvestments are acquisitions; dividends and sells are not."""
    ledger.record_transactions([
        txn(action="Buy"),
        txn(action="Reinvest Shares", day=6),
        txn(action="Cash Dividend", day=7),
        txn(action="Sell", day=8),
    ])
    acquisitions = ledger.acquisitions(since=date(2026, 1, 1))
    assert {a.date.day for a in acquisitions} == {5, 6}
    assert all(a.symbol == "ICLN" for a in acquisitions)


def test_acquisitions_mark_tax_advantaged_accounts(ledger):
    """An IRA replacement destroys the loss permanently, so the flag has to
    survive the round trip."""
    ledger.record_transactions([txn()])
    (acq,) = ledger.acquisitions(
        since=date(2026, 1, 1), tax_advantaged={"4321"}
    )
    assert not acq.is_tax_advantaged
    ledger.record_transactions([txn(symbol="CBAIX", account="4321")])
    flags = {a.symbol: a.is_tax_advantaged
             for a in ledger.acquisitions(since=date(2026, 1, 1),
                                          tax_advantaged={"4321"})}
    assert flags == {"ICLN": False, "CBAIX": True}


def test_export_csv_is_readable_by_hand(ledger, tmp_path):
    ledger.record_transactions([txn()])
    out = tmp_path / "dump.csv"
    ledger.export_csv(out)
    text = out.read_text()
    assert "ICLN" in text and "-20000.00" in text


def test_a_ledger_created_before_a_column_existed_is_migrated(tmp_path):
    """CREATE TABLE IF NOT EXISTS silently does nothing to an existing
    table, so a new column has to be added explicitly or every write to it
    fails against a ledger built by an earlier version."""
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE realized (key TEXT PRIMARY KEY, account TEXT NOT NULL,"
        " symbol TEXT NOT NULL, closed_date TEXT NOT NULL, opened_date TEXT,"
        " quantity TEXT NOT NULL, proceeds TEXT NOT NULL,"
        " cost_basis TEXT NOT NULL, gain_loss TEXT NOT NULL,"
        " term TEXT NOT NULL, wash_sale INTEGER NOT NULL, disallowed TEXT);"
    )
    conn.commit()
    conn.close()

    with Ledger(path) as led:
        assert "source" in {c["name"] for c in led.describe("realized")}
        led.record_realized([], account="6789", source="computed")


def test_migration_preserves_existing_rows(tmp_path):
    path = tmp_path / "old.db"
    with Ledger(path) as led:
        led.record_transactions([txn()])
    with Ledger(path) as led:
        assert len(led.transactions()) == 1


def test_recording_colliding_lots_is_refused(tmp_path):
    """Two lots sharing a natural key would silently overwrite one another.
    Losing basis without an error is exactly the failure this repo exists
    to avoid."""
    from investbot.ledger import CONFIDENCE_EXACT, Lot

    dup = [
        Lot("6789", "SUSL", date(2026, 8, 24), Decimal("100"),
            Decimal("137.04"), CONFIDENCE_EXACT, "sync"),
        Lot("6789", "SUSL", date(2026, 8, 24), Decimal("100"),
            Decimal("137.04"), CONFIDENCE_EXACT, "sync"),
    ]
    with Ledger(tmp_path / "l.db") as led:
        with pytest.raises(ParseError, match="identical"):
            led.record_lots(dup)
