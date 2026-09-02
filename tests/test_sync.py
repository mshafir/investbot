import datetime as dt
from decimal import Decimal

import pytest

from investbot.errors import ParseError
from investbot.ledger import CONFIDENCE_EXACT, Ledger, Lot
from investbot.brokers.protocol import Trade
from investbot.sync import (
    realize_sale, reconcile_lots, rows_from_trades, trades_from_transactions,
)

SALE = {
    "activityId": 100000000001,
    "time": "2026-08-24T14:12:31+0000",
    "type": "TRADE",
    "status": "VALID",
    "tradeDate": "2026-08-24T14:12:31+0000",
    "netAmount": "89997.90",
    "transferItems": [
        {"instrument": {"assetType": "CURRENCY", "symbol": "CURRENCY_USD"},
         "amount": "2.0", "cost": "-2.0", "feeType": "SEC_FEE"},
        {"instrument": {"assetType": "CURRENCY", "symbol": "CURRENCY_USD"},
         "amount": "0.1", "cost": "-0.1", "feeType": "TAF_FEE"},
        {"instrument": {"assetType": "COLLECTIVE_INVESTMENT", "symbol": "XLK"},
         "amount": "-500.0", "cost": "90000.00", "price": "180.00",
         "positionEffect": "CLOSING"},
    ],
}
BUY = {
    "activityId": 999,
    "tradeDate": "2026-05-05T14:00:00+0000",
    "type": "TRADE",
    "status": "VALID",
    "netAmount": "-20000.00",
    "transferItems": [
        {"instrument": {"assetType": "COLLECTIVE_INVESTMENT", "symbol": "ICLN"},
         "amount": "1000.0", "cost": "-20000.00", "price": "20.00",
         "positionEffect": "OPENING"},
    ],
}


def test_rows_carry_the_account_and_map_side_to_action():
    t = Trade("1", "XLK", "", "Sell", Decimal("500"), Decimal("180"), Decimal("2.1"),
              Decimal("89997.90"), dt.date(2026, 8, 24))
    (row,) = rows_from_trades([t], account="6789")
    assert row.account == "6789" and row.action == "Sell" and row.external_id == "1"
    assert row.quantity == Decimal("500") and row.fees == Decimal("2.1")
    assert row.amount == Decimal("89997.90") and row.trade_date == dt.date(2026, 8, 24)


def test_a_sale_becomes_a_transaction_row():
    (row,) = trades_from_transactions([SALE], account="6789")
    assert row.symbol == "XLK"
    assert row.action == "Sell"
    assert row.quantity == Decimal("500.0")
    assert row.price == Decimal("180.00")
    assert row.trade_date == dt.date(2026, 8, 24)


def test_fees_are_summed_across_fee_items():
    """Schwab splits SEC and TAF fees into separate currency legs."""
    (row,) = trades_from_transactions([SALE], account="6789")
    assert row.fees == Decimal("2.10")


def test_a_buy_is_recognised_by_direction_not_by_a_label():
    (row,) = trades_from_transactions([BUY], account="6789")
    assert row.action == "Buy"
    assert row.quantity == Decimal("1000.0")


def test_currency_legs_never_become_their_own_rows():
    rows = trades_from_transactions([SALE], account="6789")
    assert all(r.symbol != "CURRENCY_USD" for r in rows)


def test_non_valid_transactions_are_skipped():
    """A cancelled or pending trade is not a fact about the portfolio."""
    pending = {**SALE, "status": "PENDING"}
    assert trades_from_transactions([pending], account="6789") == []


def test_the_activity_id_is_the_identity():
    """Schwab's own id beats a hash of the fields: re-syncing an overlapping
    window must not double-count a fill."""
    (row,) = trades_from_transactions([SALE], account="6789")
    assert row.external_id == "100000000001"


def test_resyncing_is_idempotent(tmp_path):
    rows = trades_from_transactions([SALE, BUY], account="6789")
    with Ledger(tmp_path / "l.db") as led:
        assert led.record_transactions(rows) == 2
        assert led.record_transactions(rows) == 0


# -- realizing a sale against held lots ---------------------------------


def lot(quantity, cost, opened):
    return Lot("6789", "XLK", opened, Decimal(quantity), Decimal(cost),
               CONFIDENCE_EXACT, "lot_export")


LOTS = [
    lot("200", "130.00", dt.date(2025, 8, 4)),
    lot("100", "128.00", dt.date(2025, 8, 20)),
    lot("200", "165.00", dt.date(2026, 5, 5)),
]


def test_a_full_sale_realizes_every_lot():
    realized = realize_sale(
        lots=LOTS, symbol="XLK", quantity=Decimal("500"),
        proceeds=Decimal("89997.90"), closed=dt.date(2026, 8, 24),
        account="6789",
    )
    assert len(realized) == 3
    assert sum(r.quantity for r in realized) == Decimal("500")


def test_the_realized_gain_is_proceeds_net_of_fees_minus_basis():
    """$89,997.90 net against $71,800.00 of basis."""
    realized = realize_sale(
        lots=LOTS, symbol="XLK", quantity=Decimal("500"),
        proceeds=Decimal("89997.90"), closed=dt.date(2026, 8, 24),
        account="6789",
    )
    total = sum(r.gain_loss for r in realized)
    assert total.quantize(Decimal("0.01")) == Decimal("18197.90")


def test_terms_come_from_the_lot_open_dates():
    realized = realize_sale(
        lots=LOTS, symbol="XLK", quantity=Decimal("500"),
        proceeds=Decimal("89997.90"), closed=dt.date(2026, 8, 24),
        account="6789",
    )
    by_open = {r.opened_date: r.term for r in realized}
    assert by_open[dt.date(2026, 5, 5)] == "short"
    assert by_open[dt.date(2025, 8, 4)] == "long"


def test_a_partial_sale_consumes_lots_fifo():
    realized = realize_sale(
        lots=LOTS, symbol="XLK", quantity=Decimal("250"),
        proceeds=Decimal("45000.00"), closed=dt.date(2026, 8, 24),
        account="6789",
    )
    assert sum(r.quantity for r in realized) == Decimal("250")
    assert realized[0].opened_date == dt.date(2025, 8, 4)


def test_selling_more_than_the_lots_explain_raises():
    """Fail closed: a realized figure built on missing basis is a wrong
    tax return."""
    with pytest.raises(ParseError, match="basis"):
        realize_sale(lots=LOTS, symbol="XLK", quantity=Decimal("900"),
                     proceeds=Decimal("1"), closed=dt.date(2026, 8, 24),
                     account="6789")


# -- reconciliation ----------------------------------------------------


def test_reconcile_flags_lots_for_a_position_no_longer_held():
    drift = reconcile_lots(lots=LOTS, live={"ICLN": Decimal("1000")})
    assert any(d.symbol == "XLK" and d.live == Decimal("0") for d in drift)


def test_reconcile_flags_a_quantity_mismatch():
    drift = reconcile_lots(lots=LOTS, live={"XLK": Decimal("400")})
    (row,) = drift
    assert row.ledger == Decimal("500") and row.live == Decimal("400")


def test_reconcile_is_silent_when_everything_agrees():
    assert reconcile_lots(lots=LOTS, live={"XLK": Decimal("500")}) == ()


def test_reconcile_ignores_positions_with_no_lots():
    """A holding investbot has no basis for is a gap harvest already
    reports; it is not a reconciliation failure."""
    drift = reconcile_lots(lots=LOTS, live={"XLK": Decimal("500"),
                                            "GLDM": Decimal("600")})
    assert drift == ()


# -- reconciliation must not double-count -------------------------------


def poslot(symbol, quantity, cost):
    from investbot.ledger import GRANULARITY_POSITION
    return Lot("6789", symbol, None, Decimal(quantity), Decimal(cost),
               CONFIDENCE_EXACT, "positions_export",
               granularity=GRANULARITY_POSITION)


def test_redundant_records_for_one_holding_surface_as_drift():
    """Both granularities claiming the same shares is a real error, and
    reconcile is where it should show. Hiding it in resolution meant a
    *partial* lot record silently discarded the position basis behind it."""
    lots = [
        Lot("6789", "ICLN", dt.date(2026, 5, 5), Decimal("1000"),
            Decimal("20.00"), CONFIDENCE_EXACT, "transactions"),
        poslot("ICLN", "1000", "20.00"),
    ]
    (row,) = reconcile_lots(lots=lots, live={"ICLN": Decimal("1000")})
    assert row.ledger == Decimal("2000") and row.live == Decimal("1000")


def test_unverified_basis_does_not_count_toward_the_share_total():
    """Transaction-derived lots marked unknown are a partial picture, not a
    claim about the whole holding."""
    from investbot.ledger import CONFIDENCE_UNKNOWN
    lots = [
        Lot("6789", "BGRN", dt.date(2020, 1, 1), Decimal("1000.1234"),
            Decimal("49.5"), CONFIDENCE_EXACT, "lot_export"),
        Lot("6789", "BGRN", dt.date(2026, 8, 6), Decimal("33.0546"),
            Decimal("47.0"), CONFIDENCE_UNKNOWN, "transactions"),
    ]
    assert reconcile_lots(lots=lots, live={"BGRN": Decimal("1000.1234")}) == ()


def test_symbols_with_known_unit_mismatch_are_skipped():
    """Schwab quantifies bonds by face value in the export and in $1,000
    units over the API. That is a unit trap, not stale basis."""
    lots = [poslot("91282CMM0", "100000", "1.0423")]
    drift = reconcile_lots(lots=lots, live={"91282CMM0": Decimal("100")},
                           skip={"91282CMM0"})
    assert drift == ()


# -- applying trades to the lot ledger ---------------------------------


from investbot.ledger import TransactionRow  # noqa: E402
from investbot.sync import apply_trade  # noqa: E402


def row(action, symbol, quantity, price, amount, day=24, fees=None):
    return TransactionRow(
        account="6789", trade_date=dt.date(2026, 8, day), action=action,
        symbol=symbol, description="", quantity=Decimal(quantity),
        price=Decimal(price), fees=Decimal(fees) if fees else None,
        amount=Decimal(amount), external_id=f"{action}{symbol}{day}",
    )


def test_a_buy_creates_a_lot_at_the_fill_price():
    lots, realized = apply_trade(
        lots=[], row=row("Buy", "BGRN", "400", "47.00", "-18800.00")
    )
    (new,) = lots
    assert new.symbol == "BGRN"
    assert new.quantity == Decimal("400")
    assert new.cost_per_share == Decimal("47.00")
    assert new.open_date == dt.date(2026, 8, 24)
    assert realized == []


def test_a_buy_leaves_existing_lots_alone():
    existing = lot("100", "50.00", dt.date(2020, 1, 1))
    lots, _ = apply_trade(
        lots=[existing], row=row("Buy", "XLK", "10", "180", "-1800")
    )
    assert len(lots) == 2
    assert existing in lots


def test_a_partial_sell_reduces_the_lot_and_realizes_the_slice():
    """The case the position-vanished path misses entirely."""
    lots, realized = apply_trade(
        lots=[lot("700", "72.00", dt.date(2026, 5, 4))],
        row=row("Sell", "XLK", "300", "65.00", "19500.00"),
    )
    (remaining,) = lots
    assert remaining.quantity == Decimal("400")
    assert remaining.cost_per_share == Decimal("72.00")
    (closed,) = realized
    assert closed.quantity == Decimal("300")
    assert closed.gain_loss.quantize(Decimal("0.01")) == Decimal("-2100.00")


def test_a_full_sell_removes_the_lot():
    lots, realized = apply_trade(
        lots=[lot("100", "50.00", dt.date(2020, 1, 1))],
        row=row("Sell", "XLK", "100", "60", "6000"),
    )
    assert lots == []
    assert realized[0].gain_loss == Decimal("1000")


def test_a_sell_consumes_lots_fifo_across_several():
    lots, realized = apply_trade(
        lots=[lot("100", "50.00", dt.date(2020, 1, 1)),
              lot("100", "60.00", dt.date(2021, 1, 1))],
        row=row("Sell", "XLK", "150", "70", "10500"),
    )
    (remaining,) = lots
    assert remaining.quantity == Decimal("50")
    assert remaining.open_date == dt.date(2021, 1, 1)
    assert len(realized) == 2


def test_proceeds_are_net_of_fees():
    """Fees reduce proceeds, so they reduce the gain."""
    _, realized = apply_trade(
        lots=[lot("100", "50.00", dt.date(2020, 1, 1))],
        row=row("Sell", "XLK", "100", "60", "5997.90", fees="2.10"),
    )
    assert realized[0].gain_loss == Decimal("997.90")


def test_selling_without_basis_raises():
    with pytest.raises(ParseError, match="basis"):
        apply_trade(lots=[], row=row("Sell", "XLK", "100", "60", "6000"))


def test_other_symbols_are_untouched():
    other = Lot("6789", "ICLN", dt.date(2026, 5, 5), Decimal("1000"),
                Decimal("20.00"), CONFIDENCE_EXACT, "lot_export")
    lots, _ = apply_trade(
        lots=[other, lot("100", "50.00", dt.date(2020, 1, 1))],
        row=row("Sell", "XLK", "100", "60", "6000"),
    )
    assert lots == [other]


def test_same_day_same_price_fills_merge_into_one_lot():
    """A single order fills in many executions. Each is not a separate tax
    lot -- same day, same price is one lot -- and recording them separately
    collided on the natural key and silently dropped 291 SUSL shares."""
    lots = []
    for _ in range(3):
        lots, _ = apply_trade(
            lots=lots, row=row("Buy", "SUSL", "100", "137.04", "-13704")
        )
    (merged,) = lots
    assert merged.quantity == Decimal("300")
    assert merged.cost_per_share == Decimal("137.04")


def test_fills_at_different_prices_stay_separate():
    lots, _ = apply_trade(lots=[], row=row("Buy", "SUSL", "100", "137.04", "-13704"))
    lots, _ = apply_trade(lots=lots, row=row("Buy", "SUSL", "100", "137.03", "-13703"))
    assert len(lots) == 2


def test_fills_on_different_days_stay_separate():
    lots, _ = apply_trade(lots=[], row=row("Buy", "SUSL", "100", "137.04", "-13704", day=24))
    lots, _ = apply_trade(lots=lots, row=row("Buy", "SUSL", "100", "137.04", "-13704", day=25))
    assert len(lots) == 2
