"""Tax figures computed on a positions export older than a known fill are
confidently wrong. On 2026-09-02 the export was nine fills behind and
nothing said so."""
import datetime as dt
from decimal import Decimal

import pytest

from investbot.errors import InvestbotError, StaleLedgerError
from investbot.ledger import Ledger, PlacementRow, PositionBasis, TransactionRow

UTC = dt.timezone.utc
D1 = dt.date(2026, 8, 24)
D2 = dt.date(2026, 9, 2)


def holding():
    return PositionBasis(symbol="VTI", quantity=Decimal("10"), cost_basis=Decimal("100"),
                         market_value=Decimal("120"), reinvesting=False,
                         asset_type="COLLECTIVE_INVESTMENT")


def fill(day, action="Buy"):
    return TransactionRow(account="6789", trade_date=day, action=action, symbol="VTI",
                          description="", quantity=Decimal("1"), price=Decimal("10"),
                          fees=None, amount=Decimal("-10"), external_id=f"{day}|{action}")


def test_fresh_when_the_export_is_newer_than_every_fill(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        led.record_transactions([fill(D1)])
        led.record_holdings([holding()], account="6789", as_of=D2)
        led.assert_fresh()
        assert led.positions_as_of() == D2 and led.latest_activity() == D1


def test_an_export_dated_the_same_day_as_the_fill_is_fresh(tmp_path):
    """The export states the holding as of its own day, fills included."""
    with Ledger(tmp_path / "l.db") as led:
        led.record_transactions([fill(D2)])
        led.record_holdings([holding()], account="6789", as_of=D2)
        led.assert_fresh()


def test_stale_when_a_fill_postdates_the_export(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        led.record_holdings([holding()], account="6789", as_of=D1)
        led.record_transactions([fill(D2)])
        with pytest.raises(StaleLedgerError, match="import-positions") as exc:
            led.assert_fresh()
    assert "2026-08-24" in str(exc.value) and "2026-09-02" in str(exc.value)
    assert issubclass(StaleLedgerError, InvestbotError)


def test_a_placement_counts_as_activity(tmp_path):
    """A fill place recorded but sync has not yet pulled is still a fill."""
    with Ledger(tmp_path / "l.db") as led:
        led.record_holdings([holding()], account="6789", as_of=D1)
        led.record_placement(PlacementRow("r", "6789", "VTI", "BUY", 1, Decimal("10"), 7,
                                          dt.datetime(2026, 9, 2, 15, tzinfo=UTC), "PLACED", None))
        assert led.latest_activity() == D2
        with pytest.raises(StaleLedgerError):
            led.assert_fresh()


def test_no_export_at_all_is_stale_if_there_is_any_activity(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        led.record_transactions([fill(D1)])
        assert led.positions_as_of() is None
        with pytest.raises(StaleLedgerError, match="never"):
            led.assert_fresh()


def test_an_empty_ledger_is_fresh(tmp_path):
    with Ledger(tmp_path / "l.db") as led:
        led.assert_fresh()
        assert led.latest_activity() is None


def test_non_trade_activity_does_not_count(tmp_path):
    """A dividend row is not a change in share count the export could miss.
    Reinvestments are: they add shares."""
    with Ledger(tmp_path / "l.db") as led:
        led.record_holdings([holding()], account="6789", as_of=D1)
        led.record_transactions([fill(D2, action="Cash Dividend")])
        led.assert_fresh()
        led.record_transactions([fill(D2, action="Reinvest Shares")])
        with pytest.raises(StaleLedgerError):
            led.assert_fresh()
