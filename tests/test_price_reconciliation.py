from decimal import Decimal

from investbot.cli import resolve_prices
from investbot.ledger import PositionBasis


def holding(symbol="ICLN", quantity="1000", value="17590.00", basis="20000.00"):
    return PositionBasis(symbol=symbol, quantity=Decimal(quantity),
                         cost_basis=Decimal(basis), market_value=Decimal(value),
                         reinvesting=False, asset_type="ETFs & Closed End Funds")


def test_live_price_wins_when_units_agree():
    """Same share count in both sources means the API price is comparable
    to the export's basis, and it is fresher."""
    prices, mismatched = resolve_prices(
        holdings=[holding()], live={"ICLN": Decimal("18.00")},
        live_quantities={"ICLN": Decimal("1000")},
    )
    assert prices["ICLN"] == Decimal("18.00")
    assert mismatched == ()


def test_export_price_is_used_when_units_disagree():
    """Schwab reports bond quantity as face value in the export ($100,000)
    but in $1,000 units over the API (100). Mixing them made a note at a
    $4,480 loss read as a large gain, and it dropped out of the report
    entirely."""
    prices, mismatched = resolve_prices(
        holdings=[holding("91282CMM0", "100000", "99746.09", "104226.14")],
        live={"91282CMM0": Decimal("997.4609")},
        live_quantities={"91282CMM0": Decimal("100")},
    )
    assert prices["91282CMM0"] == Decimal("99746.09") / Decimal("100000")
    assert mismatched == ("91282CMM0",)


def test_the_mismatched_price_still_shows_a_loss():
    prices, _ = resolve_prices(
        holdings=[holding("91282CMM0", "100000", "99746.09", "104226.14")],
        live={"91282CMM0": Decimal("997.4609")},
        live_quantities={"91282CMM0": Decimal("100")},
    )
    basis_per_unit = Decimal("104226.14") / Decimal("100000")
    assert prices["91282CMM0"] < basis_per_unit


def test_symbols_absent_from_the_export_keep_their_live_price():
    prices, _ = resolve_prices(
        holdings=[], live={"VTI": Decimal("300")},
        live_quantities={"VTI": Decimal("10")},
    )
    assert prices["VTI"] == Decimal("300")


def test_a_zero_quantity_holding_is_skipped():
    prices, _ = resolve_prices(
        holdings=[holding("XX", "0", "0", "0")], live={}, live_quantities={},
    )
    assert "XX" not in prices
