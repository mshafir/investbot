from datetime import date
from decimal import Decimal

import pytest

from investbot.plan import WASH_SALE_QUARANTINE_DAYS, build_plan
from investbot.risk import ProposedOrder

AS_OF = date(2026, 8, 24)


def order(symbol, side="BUY", quantity="100", price="100"):
    return ProposedOrder(
        symbol=symbol, side=side, quantity=Decimal(quantity),
        estimated_price=Decimal(price), asset_type="COLLECTIVE_INVESTMENT",
    )


def plan(harvest=(), proposals=(), sold_recently=(), cash="0"):
    return build_plan(
        harvest=list(harvest), proposals=list(proposals), as_of=AS_OF,
        sold_at_loss=dict(sold_recently), available_cash=Decimal(cash),
    )


def test_an_unrelated_buy_is_scheduled_immediately():
    result = plan(proposals=[order("VTI")], cash="100000")
    (trade,) = result.trades
    assert trade.symbol == "VTI"
    assert trade.not_before == AS_OF
    assert trade.blockers == ()


def test_buying_back_a_harvested_symbol_is_suppressed():
    """The whole point. Selling ICLN at a loss and rebuying it the same day
    is a wash sale, and the loss vanishes into the new basis."""
    result = plan(harvest=["ICLN"], proposals=[order("ICLN")], cash="100000")
    (trade,) = [t for t in result.trades if t.side == "BUY"]
    assert trade.blockers
    assert trade.not_before == date(2026, 9, 24)
    assert (trade.not_before - AS_OF).days == WASH_SALE_QUARANTINE_DAYS


def test_the_suppressed_buy_is_reported_not_silently_dropped():
    result = plan(harvest=["ICLN"], proposals=[order("ICLN")], cash="100000")
    assert any("ICLN" in c.detail and "wash sale" in c.detail.lower()
               for c in result.conflicts)


def test_a_symbol_sold_at_a_loss_last_week_still_quarantines_a_buy():
    """The 30 days run from the sale, not from when the plan was made."""
    result = plan(proposals=[order("GRID")],
                  sold_recently={"GRID": date(2026, 8, 20)}, cash="100000")
    (trade,) = result.trades
    assert trade.blockers
    assert trade.not_before == date(2026, 9, 20)


def test_a_sale_more_than_30_days_ago_does_not_quarantine():
    result = plan(proposals=[order("GRID")],
                  sold_recently={"GRID": date(2026, 6, 1)}, cash="100000")
    (trade,) = result.trades
    assert trade.blockers == ()


def test_harvesting_and_a_rebalance_sell_do_not_double_sell():
    """Both subsystems want to reduce SUSC. That is one order, not two."""
    result = plan(harvest=["SUSC"], proposals=[order("SUSC", side="SELL")])
    sells = [t for t in result.trades if t.symbol == "SUSC" and t.side == "SELL"]
    assert len(sells) == 1


def test_buying_a_different_symbol_in_the_same_class_is_allowed():
    """Replacement securities are how you keep exposure through the window;
    only the harvested ticker itself is quarantined."""
    result = plan(harvest=["ICLN"], proposals=[order("TAN")], cash="100000")
    (trade,) = [t for t in result.trades if t.side == "BUY"]
    assert trade.blockers == ()


def test_buys_are_capped_by_available_cash():
    """A plan that spends money you do not have is not a plan."""
    result = plan(proposals=[order("VTI", quantity="100", price="100")],
                  cash="4000")
    (trade,) = result.trades
    assert trade.blockers
    assert any("cash" in c.detail.lower() for c in result.conflicts)


def test_harvest_proceeds_fund_the_same_plan():
    """Selling raises cash, so a buy that looks unaffordable against the
    opening balance may be fine once the sales are counted."""
    result = build_plan(
        harvest=["ICLN"], proposals=[order("VTI", quantity="100", price="100")],
        as_of=AS_OF, sold_at_loss={}, available_cash=Decimal("0"),
        harvest_proceeds=Decimal("28000"),
    )
    (buy,) = [t for t in result.trades if t.side == "BUY"]
    assert buy.blockers == ()


def test_sells_are_sequenced_before_buys():
    result = plan(harvest=["ICLN"], proposals=[order("VTI")], cash="100000")
    sides = [t.side for t in sorted(result.trades, key=lambda t: t.sequence)]
    assert sides.index("SELL") < sides.index("BUY")


def test_a_deferred_buy_sequences_after_everything_immediate():
    result = plan(harvest=["ICLN"], proposals=[order("ICLN"), order("VTI")],
                  cash="100000")
    by_symbol = {t.symbol: t for t in result.trades if t.side == "BUY"}
    assert by_symbol["ICLN"].sequence > by_symbol["VTI"].sequence


def test_an_empty_plan_is_not_an_error():
    result = plan()
    assert result.trades == ()
    assert result.conflicts == ()


# -- whole-position harvest vs partial rebalance sell -------------------


from investbot.plan import HarvestIntent  # noqa: E402


def intent(symbol, notional="70000", whole=True):
    return HarvestIntent(symbol=symbol, notional=Decimal(notional),
                         whole_position=whole)


def test_a_whole_position_harvest_that_dwarfs_the_rebalance_sell_is_flagged():
    """Position-level basis forces an all-or-nothing sale. When rebalancing
    wanted to trim $7k and harvesting would sell $74k, that is not the same
    order -- and quietly merging them guts the sleeve."""
    result = build_plan(
        harvest=[intent("SUSC", "74183")],
        proposals=[order("SUSC", side="SELL", quantity="320", price="22.69")],
        as_of=AS_OF, sold_at_loss={}, available_cash=Decimal("0"),
    )
    assert any("whole position" in c.detail.lower() and "SUSC" in c.detail
               for c in result.conflicts)


def test_the_flag_names_lot_details_as_the_fix():
    result = build_plan(
        harvest=[intent("SUSC", "74183")],
        proposals=[order("SUSC", side="SELL", quantity="320", price="22.69")],
        as_of=AS_OF, sold_at_loss={}, available_cash=Decimal("0"),
    )
    assert any("lot" in c.detail.lower() for c in result.conflicts)


def test_lot_level_harvest_sized_like_the_rebalance_sell_is_not_flagged():
    result = build_plan(
        harvest=[intent("SUSC", "7300", whole=False)],
        proposals=[order("SUSC", side="SELL", quantity="320", price="22.69")],
        as_of=AS_OF, sold_at_loss={}, available_cash=Decimal("0"),
    )
    assert not any("whole position" in c.detail.lower() for c in result.conflicts)


def test_harvest_notional_reaches_the_trade_row():
    result = build_plan(
        harvest=[intent("ICLN", "28610")], proposals=[], as_of=AS_OF,
        sold_at_loss={}, available_cash=Decimal("0"),
    )
    (trade,) = result.trades
    assert trade.notional == Decimal("28610")


def test_whole_position_is_about_quantity_not_basis_granularity():
    """A single-lot holding has perfect lot-level basis and is still sold
    entirely when harvested. Deciding this from basis granularity alone
    missed exactly that case."""
    result = build_plan(
        harvest=[intent("GRID", "77035", whole=True)],
        proposals=[order("GRID", side="SELL", quantity="38", price="178")],
        as_of=AS_OF, sold_at_loss={}, available_cash=Decimal("0"),
    )
    assert any("whole position" in c.detail.lower() and "GRID" in c.detail
               for c in result.conflicts)


def test_a_deliberately_sized_harvest_is_reported_as_intentional():
    """Once the harvest is sized to a loss target, exceeding the rebalance
    trim is the intent, not a defect. Calling it a problem trains the
    reader to ignore the conflicts list."""
    result = build_plan(
        harvest=[HarvestIntent("GRID", Decimal("77035"), whole_position=True,
                               lot_level=True)],
        proposals=[order("GRID", side="SELL", quantity="38", price="178")],
        as_of=AS_OF, sold_at_loss={}, available_cash=Decimal("0"),
    )
    detail = " ".join(c.detail for c in result.conflicts if c.symbol == "GRID")
    assert "import" not in detail.lower()
    assert "sized to the loss target" in detail.lower()


def test_a_large_overshoot_is_flagged_even_when_not_a_whole_position():
    """Selling 96% of a sleeve is not 'merged into one order' just because
    4% of the shares happen to be at a gain. The mismatch is what matters."""
    result = build_plan(
        harvest=[HarvestIntent("BGRN", Decimal("68610"), whole_position=False,
                               lot_level=True)],
        proposals=[order("BGRN", side="SELL", quantity="152", price="46.9")],
        as_of=AS_OF, sold_at_loss={}, available_cash=Decimal("0"),
    )
    detail = " ".join(c.detail for c in result.conflicts if c.symbol == "BGRN")
    assert "merged" not in detail.lower()
    assert "7,128" in detail or "trim" in detail.lower()


def test_a_matched_sell_is_still_reported_as_merged():
    result = build_plan(
        harvest=[HarvestIntent("SUSC", Decimal("7300"), whole_position=False,
                               lot_level=True)],
        proposals=[order("SUSC", side="SELL", quantity="320", price="22.69")],
        as_of=AS_OF, sold_at_loss={}, available_cash=Decimal("0"),
    )
    detail = " ".join(c.detail for c in result.conflicts if c.symbol == "SUSC")
    assert "merged" in detail.lower()


def test_buying_into_an_unrealized_loss_warns_about_a_future_harvest():
    """Buying GRID while it sits on a loss starts a 30-day clock: harvest
    it next month and part of the loss is disallowed against these very
    shares. Not a wash sale today, but it prices one tomorrow."""
    result = build_plan(
        harvest=[], proposals=[order("GRID", quantity="60", price="178")],
        as_of=AS_OF, sold_at_loss={}, available_cash=Decimal("100000"),
        unrealized_losses={"GRID"},
    )
    (trade,) = result.trades
    assert trade.blockers == ()          # not blocked -- it is legal today
    assert any("GRID" in c.detail and "future" in c.detail.lower()
               for c in result.conflicts)


def test_buying_a_holding_at_a_gain_carries_no_such_warning():
    result = build_plan(
        harvest=[], proposals=[order("SUSL", quantity="60", price="137")],
        as_of=AS_OF, sold_at_loss={}, available_cash=Decimal("100000"),
        unrealized_losses={"GRID"},
    )
    assert result.conflicts == ()


def test_a_symbol_being_harvested_now_is_not_double_warned():
    """It is already quarantined; a second note about a future harvest is
    noise."""
    result = build_plan(
        harvest=[HarvestIntent("ICLN", Decimal("28000"))],
        proposals=[order("ICLN", quantity="60", price="17.5")],
        as_of=AS_OF, sold_at_loss={}, available_cash=Decimal("100000"),
        unrealized_losses={"ICLN"},
    )
    assert not any("future" in c.detail.lower() for c in result.conflicts)
