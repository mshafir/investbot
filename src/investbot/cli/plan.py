"""Sequencing harvest, rebalance and deployment into one plan a person
then translates into orders.toml. See docs/JUDGMENT.md."""
import datetime as _dt
from decimal import Decimal

import typer

from investbot import cli as _cli
from investbot import rebalance
from investbot.cli import app
from investbot.ledger import DEFAULT_LEDGER_PATH, Ledger
from investbot.plan import HarvestIntent, build_plan
from investbot.state import state_from_account
from investbot.tlh import harvest_candidates, loss_target_for, realized_summary, size_harvest


def _print_goals(policy, *, heading: bool = True) -> None:
    """The soft rules, for whoever is about to translate a plan into orders."""
    if not policy.goals:
        typer.echo("No goals declared. Add [[goals]] tables to portfolio.toml; "
                   "see portfolio.example.toml for the shape.")
        return
    if heading:
        typer.echo("GOALS -- applied by hand when a plan becomes orders.toml.")
        typer.echo("  judgment: yours to apply.  code: a guard applies it.\n")
    for g in policy.goals:
        where = f"  [{g.enforced_in}]" if g.enforced_in else ""
        typer.echo(f"  {g.enforced_by:<9}{g.id}{where}")
        typer.echo(f"           {g.statement}")
        if g.rationale:
            typer.echo(f"           -- {g.rationale}")
    typer.echo("")


@app.command()
def goals(policy_path: str = typer.Option("portfolio.toml", "--policy")) -> None:
    """Print the portfolio's goals: the soft rules behind every trade decision."""
    _print_goals(_cli._load_policy(policy_path))


@app.command()
def plan(
    min_loss: str = typer.Option("250", "--min-loss"),
    loss_target: str = typer.Option(
        None, "--loss-target",
        help="Loss to harvest, as a positive number. Default: enough to "
             "offset realized gains plus the $3,000 annual allowance.",
    ),
    band: str = typer.Option(
        "0.02", "--band",
        help="How far below target a class may be driven to fund a harvest.",
    ),
    ledger_path: str = typer.Option(str(DEFAULT_LEDGER_PATH), "--ledger"),
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
    stale_ok: bool = typer.Option(
        False, "--stale-ok",
        help="Report even if the positions export predates a known fill.",
    ),
) -> None:
    """Sequence harvesting, rebalancing and cash deployment into one plan.

    Harvest and rebalance are each correct alone and dangerous together: the
    rebalancer will buy back a symbol the harvester just sold at a loss.
    This refuses that combination instead of quietly producing it.
    """
    policy = _cli._load_policy(policy_path)
    accounts = _cli._broker().accounts()
    account = max(accounts, key=lambda a: a.balances.liquidation_value)
    today = _dt.date.today()
    quantities = _cli.live_quantities(accounts)

    state = state_from_account(account, as_of=today)

    with Ledger(ledger_path) as ledger:
        _cli._require_fresh(ledger, stale_ok)
        prices, _ = _cli.resolve_prices(
            holdings=ledger.holdings(), live=_cli._live_prices(accounts),
            live_quantities=quantities,
        )
        report = harvest_candidates(
            lots=ledger.lots(), prices=prices, as_of=today,
            acquisitions=ledger.acquisitions(
                since=today - _dt.timedelta(days=400)),
            min_loss=Decimal(min_loss),
            reinvesting=ledger.reinvesting_symbols(),
            hold_only=policy.hold_only,
        )
        realized = ledger.realized(since=_dt.date(today.year, 1, 1))
        recent = {
            r.symbol: r.closed_date
            for r in ledger.realized(since=today - _dt.timedelta(days=40))
            if r.gain_loss < 0
        }

    # How much loss is actually worth realising. Past the point where losses
    # offset gains plus the annual ordinary-income allowance, the remainder
    # only carries forward -- while the sale has already emptied a sleeve.
    banked = realized_summary(realized).net if realized else Decimal("0")
    if loss_target is not None:
        target = -Decimal(loss_target)
    else:
        target = loss_target_for(banked)

    # Each class may be driven `band` below target to fund a harvest.
    total = state.total_value()
    class_values = state.class_values(policy)
    room = {
        name: max(
            value - (policy.target_of(name) - Decimal(band)) * total,
            Decimal("0"),
        )
        for name, value in class_values.items()
    }
    class_of = {
        symbol: cls.name for cls in policy.classes for symbol in cls.symbols
    }

    sizing = size_harvest(
        candidates=[c for c in report.candidates
                    if c.symbol not in policy.hold_only],
        prices=prices, loss_target=target,
        class_of=class_of, class_room=room,
    )
    harvest = [
        HarvestIntent(
            symbol=s.symbol, notional=s.notional,
            whole_position=s.fraction >= Decimal("1"),
            lot_level=True,
        )
        for s in sizing.sales
    ]
    proceeds = sum((h.notional for h in harvest), Decimal("0"))

    # Rebalance against the portfolio the harvest actually leaves behind.
    # Computed against the pre-harvest state, the buy side sizes to holdings
    # that are about to be sold and to cash that has not been raised yet.
    post_harvest = state.after(
        {s.symbol: -s.quantity for s in sizing.sales}
    )
    proposals = rebalance.propose(post_harvest, policy)

    result = build_plan(
        harvest=harvest, proposals=proposals, as_of=today,
        sold_at_loss=recent,
        available_cash=account.balances.cash_balance,
        harvest_proceeds=proceeds,
        unrealized_losses={c.symbol for c in report.candidates},
    )

    typer.echo("")
    _print_goals(policy)
    typer.echo(f"Plan for account {account.display_number} as of {today}")
    typer.echo(f"  Realized so far   : {banked:>14,.2f}")
    typer.echo(f"  Loss worth taking : {target:>14,.2f}")
    typer.echo(f"  Loss this captures: {sizing.loss_captured:>14,.2f}")
    typer.echo(f"  Cash on hand      : {account.balances.cash_balance:>14,.2f}")
    typer.echo(f"  Harvest proceeds  : {proceeds:>14,.2f}\n")

    if sizing.sales:
        typer.echo("  Harvest sizing:")
        for sale in sizing.sales:
            limit = f" (capped by {sale.limited_by})" if sale.limited_by else ""
            typer.echo(
                f"    {sale.symbol:<10}{sale.quantity:>12,.4f} sh"
                f"{sale.notional:>13,.2f}{sale.loss:>12,.2f}"
                f"  {sale.fraction * 100:>5.1f}% of position{limit}"
            )
        if sizing.unreachable > 0:
            typer.echo(
                f"\n    {sizing.unreachable:,.2f} of the target could not be "
                f"reached without driving a class more than {Decimal(band)*100:.0f}pp "
                f"below target."
            )
        typer.echo("")

    typer.echo(f"{'WHEN':<12}{'SIDE':<6}{'SYMBOL':<9}{'NOTIONAL':>13}  REASON")
    for trade in result.trades:
        when = "now" if trade.is_ready else trade.not_before.isoformat()
        notional = f"{trade.notional:,.2f}" if trade.notional else "all"
        typer.echo(
            f"{when:<12}{trade.side:<6}{trade.symbol:<9}{notional:>13}  {trade.reason}"
        )

    if result.conflicts:
        typer.echo("\n  Conflicts resolved by this plan:")
        for conflict in result.conflicts:
            typer.echo(f"    [{conflict.symbol}] {conflict.detail}")

    typer.echo(
        f"\n  {len(result.ready)} trades ready now, {len(result.deferred)} deferred."
        "\n  Reporting only: no order is placed by this command."
    )
