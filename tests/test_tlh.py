from datetime import date
from decimal import Decimal

import pytest

from investbot.ledger import CONFIDENCE_DERIVED, CONFIDENCE_EXACT, CONFIDENCE_UNKNOWN, Lot
from investbot.tlh import harvest_candidates
from investbot.washsale import Acquisition

AS_OF = date(2026, 8, 23)


def lot(symbol="ICLN", quantity="1000", cost="20.00", opened=date(2026, 5, 5),
        confidence=CONFIDENCE_EXACT, account="6789"):
    return Lot(account=account, symbol=symbol, open_date=opened,
               quantity=Decimal(quantity), cost_per_share=Decimal(cost),
               confidence=confidence, source="transactions")


def report(lots, prices=None, acquisitions=(), **kw):
    return harvest_candidates(
        lots=lots,
        prices=prices or {"ICLN": Decimal("17.5900")},
        as_of=AS_OF,
        acquisitions=list(acquisitions),
        **kw,
    )


def test_a_loss_position_becomes_a_candidate():
    rep = report([lot()])
    (candidate,) = rep.candidates
    assert candidate.symbol == "ICLN"
    assert candidate.loss == Decimal("-2410.00")


def test_a_gain_position_is_not_a_candidate():
    rep = report([lot(cost="10.00")])
    assert rep.candidates == ()


def test_derived_basis_is_never_recommended():
    """The guard that matters. A wrong basis is a wrong tax return, so
    anything short of verified is reported as a gap, not a trade."""
    rep = report([lot(confidence=CONFIDENCE_DERIVED)])
    assert rep.candidates == ()
    assert [g.symbol for g in rep.insufficient] == ["ICLN"]


def test_unknown_basis_is_never_recommended():
    rep = report([lot(confidence=CONFIDENCE_UNKNOWN)])
    assert rep.candidates == ()
    assert rep.insufficient[0].reason


def test_insufficient_basis_is_reported_once_per_symbol():
    rep = report([lot(confidence=CONFIDENCE_UNKNOWN),
                  lot(confidence=CONFIDENCE_UNKNOWN, opened=date(2026, 6, 1))])
    assert len(rep.insufficient) == 1


def test_holding_period_is_short_inside_a_year():
    (candidate,) = report([lot()]).candidates
    assert candidate.holding_period == "short"


def test_holding_period_is_long_after_more_than_a_year():
    (candidate,) = report([lot(opened=date(2025, 1, 2))]).candidates
    assert candidate.holding_period == "long"


def test_exactly_one_year_is_still_short_term():
    """More than one year is the test. A sale on the anniversary is short."""
    (candidate,) = report([lot(opened=date(2025, 8, 23))]).candidates
    assert candidate.holding_period == "short"


def test_a_wash_sale_reduces_the_usable_loss():
    acq = Acquisition(account="6789", symbol="ICLN", date=date(2026, 8, 10),
                      quantity=Decimal("164"))
    (candidate,) = report([lot()], acquisitions=[acq]).candidates
    assert candidate.wash_sale.is_wash_sale
    assert candidate.net_loss > candidate.loss
    assert candidate.blockers


def test_an_ira_replacement_is_flagged_as_permanent():
    acq = Acquisition(account="4321", symbol="ICLN", date=date(2026, 8, 10),
                      quantity=Decimal("1000"), is_tax_advantaged=True)
    (candidate,) = report([lot()], acquisitions=[acq]).candidates
    assert candidate.wash_sale.permanently_disallowed
    assert any("permanent" in b.lower() for b in candidate.blockers)


def test_a_clean_candidate_has_no_blockers():
    (candidate,) = report([lot()]).candidates
    assert candidate.blockers == ()


def test_candidates_rank_by_usable_loss():
    prices = {"ICLN": Decimal("12.00"), "GRID": Decimal("180.00"),
              "NUKZ": Decimal("65.00")}
    lots = [lot(), lot(symbol="GRID", quantity="400", cost="190.00"),
            lot(symbol="NUKZ", quantity="700", cost="72.00")]
    rep = report(lots, prices=prices)
    assert [c.symbol for c in rep.candidates] == ["ICLN", "NUKZ", "GRID"]


def test_total_harvestable_sums_usable_losses():
    prices = {"ICLN": Decimal("17.59"), "NUKZ": Decimal("65.00")}
    lots = [lot(), lot(symbol="NUKZ", quantity="700", cost="72.00")]
    rep = report(lots, prices=prices)
    assert rep.total_harvestable == Decimal("-7310.00")


def test_min_loss_filters_trivial_candidates():
    rep = report([lot(quantity="1", cost="20.00")], min_loss=Decimal("100"))
    assert rep.candidates == ()


def test_a_missing_price_is_a_gap_not_a_zero():
    """A symbol with no quote must not read as a 100% loss."""
    rep = report([lot(symbol="FXF")], prices={})
    assert rep.candidates == ()
    assert [g.symbol for g in rep.insufficient] == ["FXF"]


def test_scope_names_the_accounts_actually_checked():
    """Wash sales in an account investbot cannot see are invisible to it,
    so the report has to state what it looked at."""
    rep = report([lot()], scope=("6789", "4321"))
    assert rep.scope == ("6789", "4321")


# -- forward-looking reinvestment warning ------------------------------


def reinvestment(day, symbol="ICLN"):
    return Acquisition(account="6789", symbol=symbol, date=day,
                       quantity=Decimal("5.7"), is_reinvestment=True)


def test_active_drip_warns_about_the_forward_window():
    """The 30 days *after* a sale matter as much as the 30 before, and a
    monthly reinvestment will land inside them."""
    drips = [reinvestment(date(2026, 6, 4)), reinvestment(date(2026, 7, 7)),
             reinvestment(date(2026, 8, 6))]
    (candidate,) = report([lot()], acquisitions=drips).candidates
    assert any("reinvest" in w.lower() for w in candidate.warnings)


def test_a_single_old_reinvestment_does_not_warn():
    """One reinvestment long ago is not evidence of an active schedule."""
    (candidate,) = report([lot()],
                          acquisitions=[reinvestment(date(2025, 1, 4))]).candidates
    assert candidate.warnings == ()


def test_no_drip_means_no_warning():
    (candidate,) = report([lot()]).candidates
    assert candidate.warnings == ()


def test_drip_on_another_symbol_is_irrelevant():
    drips = [reinvestment(date(2026, 7, 7), symbol="BGRN"),
             reinvestment(date(2026, 8, 6), symbol="BGRN")]
    (candidate,) = report([lot()], acquisitions=drips).candidates
    assert candidate.warnings == ()


# -- position-level basis ----------------------------------------------


from investbot.ledger import GRANULARITY_POSITION  # noqa: E402


def poslot(symbol="ICLN", quantity="1000", cost="20.00", account="6789"):
    return Lot(account=account, symbol=symbol, open_date=None,
               quantity=Decimal(quantity), cost_per_share=Decimal(cost),
               confidence=CONFIDENCE_EXACT, source="positions_export",
               granularity=GRANULARITY_POSITION)


def test_position_level_basis_produces_a_candidate():
    """Exact basis for the whole position is enough to harvest all of it."""
    (candidate,) = report([poslot()]).candidates
    assert candidate.loss == Decimal("-2410.00")


def test_position_level_basis_has_an_unknown_holding_period():
    """No open date means no way to say short or long term."""
    (candidate,) = report([poslot()]).candidates
    assert candidate.holding_period == "unknown"


def test_position_level_basis_says_it_is_whole_position_only():
    (candidate,) = report([poslot()]).candidates
    assert any("whole position" in w.lower() for w in candidate.warnings)


def test_every_verified_record_counts():
    """Resolution no longer picks a winner between granularities -- lot
    records can be partial, and superseding on that loses basis. Redundant
    records are prevented at import time instead."""
    rep = report([poslot(), lot()])
    assert rep.candidates[0].quantity == Decimal("2000")


def test_position_level_is_used_when_lots_are_unverified():
    rep = report([poslot(), lot(confidence=CONFIDENCE_UNKNOWN)])
    assert len(rep.candidates) == 1
    assert rep.candidates[0].holding_period == "unknown"
    assert rep.insufficient == ()


def test_explicit_reinvesting_flag_warns_without_transaction_history():
    """The positions export reports the DRIP setting itself, which beats
    inferring it from past distributions."""
    (candidate,) = report([lot()], reinvesting=frozenset({"ICLN"})).candidates
    assert any("reinvest" in w.lower() for w in candidate.warnings)


def test_hold_only_symbols_are_flagged_not_hidden():
    """A hold_only holding still counts for measurement, so its loss is
    worth seeing -- it just should not be traded."""
    (candidate,) = report([lot()], hold_only=frozenset({"ICLN"})).candidates
    assert any("hold_only" in w for w in candidate.warnings)


def test_a_tradable_symbol_carries_no_hold_only_note():
    (candidate,) = report([lot()], hold_only=frozenset({"GRID"})).candidates
    assert not any("hold_only" in w for w in candidate.warnings)


def test_partial_lot_basis_combines_with_position_basis():
    """A buy adds lot-level basis covering only the new shares. Treating
    that as superseding the position-level record silently discards basis
    for everything held before it -- the whole prior position vanished."""
    lots = [
        poslot("ETHO", "1000.5", "85.00"),                 # the pre-existing holding
        lot(symbol="ETHO", quantity="200", cost="82.12"),  # today's buy
    ]
    rep = report(lots, prices={"ETHO": Decimal("81.00")})
    (candidate,) = rep.candidates
    assert candidate.quantity == Decimal("1200.5")


def test_summing_never_hides_a_reconciliation_error():
    """If both records claim the same shares the total overshoots, which is
    reconcile_lots' job to catch -- not something to paper over here."""
    lots = [poslot("ETHO", "1200.5", "85.00"),
            lot(symbol="ETHO", quantity="200", cost="82.12")]
    rep = report(lots, prices={"ETHO": Decimal("81.00")})
    assert rep.candidates[0].quantity == Decimal("1400.5")
