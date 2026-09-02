"""Command line interface."""
import tomllib

import typer
from pydantic import ValidationError

import datetime as _dt
from decimal import Decimal
from pathlib import Path

from .. import rebalance, simulate
from ..analytics import allocation_by_asset_type, allocation_by_symbol, cash_drag
from .. import edgar
from .. import lookthrough as lookthrough_
from ..lookthrough import SUBSTANTIAL_IDENTITY_CAVEAT
from ..funds import (
    FOSSIL_PROXY_CAVEAT,
    profiles,
    sector_exposure,
    weighted_expense_ratio,
    weighted_fossil_proxy,
)
from ..audit import DEFAULT_AUDIT_PATH, AuditLog
from ..execute import execute_orders
from ..orderfile import load_orders
from ..orders import limit_price_for
from ..history import build_history
from ..market import MARKET_HOURS_PATH, StaleQuoteError, tradable_quote
from ..risk import ProposedOrder, load_limits
from ..policy import load_policy
from ..state import state_from_account
from ..substitutes import find as find_substitutes
from ..yahoo import fetch_adjusted_closes
from ..auth import load_client, login, login_manual, token_status
from ..client import InvestbotClient
from ..config import load_settings
from ..errors import InvestbotError
from ..imports import (
    derive_lots,
    infer_account,
    parse_positions_csv,
    infer_account_from_file,
    loss_target_for,
    parse_lot_details_csv,
    parse_realized_csv,
    parse_transactions_csv,
    position_lots,
    realized_summary,
)
from ..ledger import DEFAULT_LEDGER_PATH, GRANULARITY_POSITION, Ledger
from ..sync import apply_trade, realize_sale, reconcile_lots, trades_from_transactions
from ..plan import HarvestIntent, build_plan
from ..tlh import harvest_candidates, offset_plan, size_harvest

app = typer.Typer(help="Inspect a Charles Schwab portfolio.", no_args_is_help=True)


def _settings():
    """Load settings, turning a missing .env into an actionable message."""
    try:
        return load_settings()
    except ValidationError:
        typer.echo(
            "Missing Schwab credentials.\n"
            "  1. cp .env.example .env\n"
            "  2. Fill in SCHWAB_APP_KEY and SCHWAB_APP_SECRET "
            "from https://developer.schwab.com"
        )
        raise typer.Exit(1)


def _client():
    """Build a client, turning investbot errors into clean CLI exits."""
    try:
        return InvestbotClient.from_settings(_settings())
    except InvestbotError as exc:
        typer.echo(str(exc))
        raise typer.Exit(1)


def _load_policy(path: str):
    """Load the allocation policy, turning absence into an actionable message."""
    try:
        return load_policy(Path(path))
    except FileNotFoundError:
        typer.echo(
            f"No {path}. Copy portfolio.example.toml to portfolio.toml and edit it."
        )
        raise typer.Exit(1)
    except InvestbotError as exc:
        typer.echo(f"Invalid policy: {exc}")
        raise typer.Exit(1)


def _account_last_four(account) -> str:
    """The ledger stores last-4 only; display_number carries the mask."""
    return account.display_number[-4:]


def live_quantities(accounts) -> dict:
    """Shares per symbol across every account.

    Summed, not overwritten. A symbol held in two accounts -- SUSL in both
    the taxable account and the Roth -- otherwise reports only whichever
    account happened to be iterated last, and reconciliation then accuses a
    correct ledger of being stale.
    """
    totals: dict = {}
    for account in accounts:
        for position in account.positions:
            if position.quantity > 0:
                totals[position.symbol] = (
                    totals.get(position.symbol, Decimal("0")) + position.quantity
                )
    return totals


def _live_prices(accounts) -> dict:
    """Derive price per share from reported market value.

    Avoids a quotes call, which needs the separately-approved Market Data
    entitlement that portfolio inspection does not.
    """
    prices = {}
    for account in accounts:
        for position in account.positions:
            if position.quantity > 0:
                prices[position.symbol] = position.market_value / position.quantity
    return prices


def resolve_prices(*, holdings, live, live_quantities):
    """Price each symbol in units consistent with its recorded cost basis.

    Schwab reports fixed income differently in the two sources: the export
    quantifies a note by face value ($100,000) while the API quantifies it
    in $1,000 units (100). Pricing export-sourced basis with an API-derived
    per-unit price therefore compares numbers 1,000x apart -- it made a note
    sitting on a $4,480 loss read as a large gain, so it never appeared as a
    candidate at all.

    Where the two share counts agree the units agree, and the live price is
    preferred because it is fresher. Where they disagree, the export prices
    itself and the symbol is reported as mismatched.
    """
    prices, mismatched = dict(live), []
    for holding in holdings:
        if holding.quantity <= 0:
            continue
        if live_quantities.get(holding.symbol) == holding.quantity:
            continue
        prices[holding.symbol] = holding.market_value / holding.quantity
        if holding.symbol in live_quantities:
            mismatched.append(holding.symbol)
    return prices, tuple(sorted(mismatched))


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
    _print_goals(_load_policy(policy_path))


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
) -> None:
    """Sequence harvesting, rebalancing and cash deployment into one plan.

    Harvest and rebalance are each correct alone and dangerous together: the
    rebalancer will buy back a symbol the harvester just sold at a loss.
    This refuses that combination instead of quietly producing it.
    """
    policy = _load_policy(policy_path)
    accounts = _client().get_accounts()
    account = max(accounts, key=lambda a: a.balances.liquidation_value)
    today = _dt.date.today()
    quantities = live_quantities(accounts)

    state = state_from_account(account, as_of=today)

    with Ledger(ledger_path) as ledger:
        prices, _ = resolve_prices(
            holdings=ledger.holdings(), live=_live_prices(accounts),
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


# Subcommand modules register themselves on `app`. Imported last so every
# shared helper above is defined when they look it up.
from . import auth  # noqa: E402,F401
from . import inspect  # noqa: E402,F401
from . import backtest  # noqa: E402,F401
from . import lookthrough  # noqa: E402,F401
from . import tax  # noqa: E402,F401
from . import trade  # noqa: E402,F401
