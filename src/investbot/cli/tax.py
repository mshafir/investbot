"""The tax-lot ledger: importing exports, harvesting, and syncing."""
import datetime as _dt
from pathlib import Path
from decimal import Decimal

import typer

from investbot import cli as _cli
from investbot.cli import app
from investbot.errors import InvestbotError
from investbot.brokers.schwab.exports import (
    contradicted_lots, fully_covered,
    derive_lots,
    infer_account,
    infer_account_from_file,
    parse_lot_details_csv,
    parse_positions_csv,
    parse_realized_csv,
    parse_transactions_csv,
    position_lots,
)
from investbot.ledger import (
    DEFAULT_LEDGER_PATH, GRANULARITY_LOT, GRANULARITY_POSITION, Ledger,
)
from investbot import orderfile
from investbot.sync import (
    apply_trade, realize_sale, reconcile_lots, rows_from_trades, settle_placements,
)
from investbot.tlh import harvest_candidates, offset_plan, realized_summary


@app.command(name="import-transactions")
def import_transactions(
    path: str = typer.Argument(..., help="Schwab transaction export CSV"),
    account: str = typer.Option(None, "--account", help="Account last-4"),
    ledger_path: str = typer.Option(str(DEFAULT_LEDGER_PATH), "--ledger"),
) -> None:
    """Import a Schwab transaction export into the local tax-lot ledger.

    Re-importing an overlapping date range is safe: rows merge on a natural
    key rather than accumulating duplicates.
    """
    broker = _cli._broker()
    accounts = broker.accounts()
    known = {_cli._account_last_four(a) for a in accounts}
    try:
        resolved = account or infer_account(path, known)
        rows = parse_transactions_csv(path, account=resolved)
    except InvestbotError as exc:
        typer.echo(str(exc))
        raise typer.Exit(1)

    with Ledger(ledger_path) as ledger:
        added = ledger.record_transactions(rows)
        typer.echo(
            f"Imported {len(rows)} rows for ****{resolved} "
            f"({added} new, {len(rows) - added} already known)."
        )
        target = next(
            (a for a in accounts if _cli._account_last_four(a) == resolved), None
        )
        if target is None:
            typer.echo(f"  No live account ****{resolved}; lots not rebuilt.")
            return

        history = ledger.transactions()
        exact, unknown = [], []
        for position in target.positions:
            lots = derive_lots(
                history,
                symbol=position.symbol,
                live_quantity=position.quantity,
                account=resolved,
            )
            if not lots:
                unknown.append(position.symbol)
                continue
            ledger.record_lots(lots)
            (exact if lots[0].confidence == "exact" else unknown).append(
                position.symbol
            )

        ledger.mark_all_applied({p.symbol for p in target.positions})
        typer.echo(f"\n  Basis verified  ({len(exact)}): {', '.join(sorted(exact)) or '-'}")
        typer.echo(f"  Basis incomplete({len(unknown)}): {', '.join(sorted(unknown)) or '-'}")
        typer.echo(
            "\n  Incomplete means the imported history does not account for "
            "every share held.\n  Those positions are recorded but will not "
            "produce harvest candidates."
        )


@app.command()
def lots(
    symbol: str = typer.Argument(None, help="Restrict to one symbol"),
    ledger_path: str = typer.Option(str(DEFAULT_LEDGER_PATH), "--ledger"),
) -> None:
    """Show open tax lots recorded in the ledger."""
    with Ledger(ledger_path) as ledger:
        rows = ledger.lots(symbol=symbol)
    if not rows:
        typer.echo("No lots recorded. Run `investbot import-transactions` first.")
        return
    typer.echo(
        f"{'SYMBOL':<10}{'ACCT':>6}{'OPENED':>12}{'QTY':>14}"
        f"{'COST/SH':>12}{'BASIS':>14}  CONFIDENCE"
    )
    for lot in rows:
        typer.echo(
            f"{lot.symbol:<10}{'****' + lot.account:>6}"
            f"{lot.open_date.isoformat() if lot.open_date else '-':>12}{lot.quantity:>14,.4f}"
            f"{lot.cost_per_share:>12,.4f}{lot.cost_basis:>14,.2f}"
            f"  {lot.confidence}"
        )


@app.command()
def harvest(
    min_loss: str = typer.Option("100", "--min-loss", help="Ignore losses below this"),
    ledger_path: str = typer.Option(str(DEFAULT_LEDGER_PATH), "--ledger"),
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
    stale_ok: bool = typer.Option(
        False, "--stale-ok",
        help="Report even if the positions export predates a known fill.",
    ),
) -> None:
    """Report tax-loss harvest candidates. Never places an order."""
    policy = _cli._load_policy(policy_path)
    accounts = _cli._broker().accounts()
    today = _dt.date.today()
    quantities = _cli.live_quantities(accounts)
    tax_advantaged = {
        acct for acct in policy.registrations if policy.is_tax_advantaged(acct)
    }

    with Ledger(ledger_path) as ledger:
        _cli._require_fresh(ledger, stale_ok)
        prices, mismatched = _cli.resolve_prices(
            holdings=ledger.holdings(),
            live=_cli._live_prices(accounts),
            live_quantities=quantities,
        )
        report = harvest_candidates(
            lots=ledger.lots(),
            prices=prices,
            as_of=today,
            acquisitions=ledger.acquisitions(
                since=today - _dt.timedelta(days=400),
                tax_advantaged=tax_advantaged,
            ),
            min_loss=Decimal(min_loss),
            scope=tuple(sorted(_cli._account_last_four(a) for a in accounts)),
            reinvesting=ledger.reinvesting_symbols(),
            hold_only=policy.hold_only,
        )
        realized = ledger.realized(since=_dt.date(today.year, 1, 1))

    if not report.candidates:
        typer.echo("No harvest candidates with verified cost basis.")
    else:
        typer.echo(f"{'SYMBOL':<10}{'ACCT':>6}{'QTY':>13}{'BASIS':>14}"
                   f"{'VALUE':>14}{'LOSS':>13}{'USABLE':>13}  TERM")
        for c in report.candidates:
            typer.echo(
                f"{c.symbol:<10}{'****' + c.account:>6}{c.quantity:>13,.4f}"
                f"{c.cost_basis:>14,.2f}{c.market_value:>14,.2f}"
                f"{c.loss:>13,.2f}{c.net_loss:>13,.2f}  {c.holding_period}"
            )
        typer.echo(f"\n  Total usable loss: {report.total_harvestable:>14,.2f}")

        for c in report.candidates:
            for note in c.blockers:
                typer.echo(f"\n  [BLOCKED] {c.symbol}: {note}")
            for note in c.warnings:
                typer.echo(f"\n  [WARNING] {c.symbol}: {note}")

    if report.insufficient:
        typer.echo("\n  Insufficient basis (not harvestable without more history):")
        for gap in report.insufficient:
            typer.echo(f"    {gap.symbol:<10} {gap.reason}")

    if realized:
        summary = realized_summary(realized)
        typer.echo(
            f"\n  Already realized in {today.year}: {summary.net:>14,.2f}"
            f"  (long {summary.long_term:,.2f} / short {summary.short_term:,.2f})"
        )
        combined = summary.net + report.total_harvestable
        if combined < 0:
            deductible = min(-combined, Decimal("3000"))
            typer.echo(
                f"  Harvesting everything above would put {combined:,.2f} of net "
                f"capital loss on the year.\n"
                f"  Only {deductible:,.2f} offsets ordinary income now; "
                f"{-combined - deductible:,.2f} carries forward."
            )

    if mismatched:
        typer.echo(
            f"\n  Priced from the positions export (API units disagree): "
            f"{', '.join(mismatched)}."
            "\n  Schwab quantifies these differently in the two sources."
        )

    typer.echo(
        f"\n  Wash sales checked across accounts: "
        f"{', '.join('****' + a for a in report.scope)}."
        "\n  Purchases elsewhere are invisible to this check."
        "\n  Reporting only: no order is placed by this command."
    )


@app.command(name="ledger-export")
def ledger_export(
    out: str = typer.Argument(..., help="Destination CSV path"),
    ledger_path: str = typer.Option(str(DEFAULT_LEDGER_PATH), "--ledger"),
) -> None:
    """Dump the ledger to CSV for hand auditing."""
    with Ledger(ledger_path) as ledger:
        written = ledger.export_csv(out)
        count = len(ledger.transactions())
    typer.echo(f"Wrote {count} transactions to {written}")


@app.command(name="import-positions")
def import_positions(
    path: str = typer.Argument(..., help="Schwab positions export CSV"),
    account: str = typer.Option(None, "--account", help="Account last-4"),
    ledger_path: str = typer.Option(str(DEFAULT_LEDGER_PATH), "--ledger"),
) -> None:
    """Import position-level cost basis and reinvestment settings.

    Position-level basis is exact for a whole-position sale. Selecting
    individual lots, or knowing the holding period, still needs the
    lot-detail export.
    """
    broker = _cli._broker()
    accounts = broker.accounts()
    known = {_cli._account_last_four(a) for a in accounts}
    try:
        resolved = account or infer_account_from_file(path, known)
        rows = parse_positions_csv(path)
    except InvestbotError as exc:
        typer.echo(f"{exc}\n  Pass --account explicitly, e.g. "
                   f"--account {sorted(known)[0]}")
        raise typer.Exit(1)

    with Ledger(ledger_path) as ledger:
        ledger.record_holdings(rows, account=resolved, as_of=_dt.date.today())
        covered = ledger.lot_coverage(account=resolved)
        fresh = position_lots(rows, account=resolved, covered=covered)
        # The export restates each holding in full, so any older position
        # record for these symbols is superseded rather than added to; lot
        # records the export contradicts are stale and go too. Lot records
        # that only partly cover a holding stay: `fresh` holds just the rest.
        superseded = {lot.symbol for lot in fresh} | fully_covered(
            rows, covered=covered)
        for symbol in superseded:
            ledger.drop_lots(
                symbol=symbol, account=resolved,
                granularity=GRANULARITY_POSITION,
            )
        for symbol in contradicted_lots(rows, covered=covered):
            ledger.drop_lots(
                symbol=symbol, account=resolved, granularity=GRANULARITY_LOT,
            )
        ledger.record_lots(fresh)
        ledger.mark_all_applied({r.symbol for r in rows})
        drip = sorted(r.symbol for r in rows if r.reinvesting)

    losses = sorted(
        (r for r in rows if r.unrealized < 0), key=lambda r: r.unrealized
    )
    typer.echo(f"Imported {len(rows)} positions for ****{resolved}.")
    typer.echo(f"\n  Reinvesting ({len(drip)}): {', '.join(drip) or '-'}")
    typer.echo("  Those must be switched to cash dividends before any sale.")
    if losses:
        typer.echo("\n  Positions at a loss:")
        for row in losses:
            typer.echo(f"    {row.symbol:<10}{row.unrealized:>13,.2f}")


@app.command(name="import-realized")
def import_realized(
    path: str = typer.Argument(..., help="Schwab realized gain/loss export CSV"),
    account: str = typer.Option(None, "--account", help="Account last-4"),
    ledger_path: str = typer.Option(str(DEFAULT_LEDGER_PATH), "--ledger"),
) -> None:
    """Import closed lots, so harvest can say what a loss is worth this year."""
    broker = _cli._broker()
    known = {_cli._account_last_four(a) for a in broker.accounts()}
    try:
        resolved = account or infer_account_from_file(path, known)
        rows = parse_realized_csv(path)
    except InvestbotError as exc:
        typer.echo(str(exc))
        raise typer.Exit(1)

    with Ledger(ledger_path) as ledger:
        superseded = ledger.drop_computed_realized({r.symbol for r in rows})
        added = ledger.record_realized(rows, account=resolved)
    summary = realized_summary(rows)
    typer.echo(
        f"Imported {len(rows)} closed lots for ****{resolved} ({added} new)."
    )
    if superseded:
        typer.echo(
            f"  Replaced {superseded} FIFO-computed rows: this export knows "
            f"which lots were actually sold."
        )
    typer.echo(f"  Long-term  : {summary.long_term:>14,.2f}")
    typer.echo(f"  Short-term : {summary.short_term:>14,.2f}")
    typer.echo(f"  Net        : {summary.net:>14,.2f}")
    typer.echo(
        f"\n  Deductible against ordinary income this year: "
        f"{summary.deductible_this_year:,.2f}"
        f"\n  Carried forward: {summary.carryforward:,.2f}"
    )


@app.command(name="import-lots")
def import_lots(
    path: str = typer.Argument(..., help="Schwab lot-details export CSV"),
    account: str = typer.Option(None, "--account", help="Account last-4"),
    symbol: str = typer.Option(None, "--symbol", help="Override the title's ticker"),
    ledger_path: str = typer.Option(str(DEFAULT_LEDGER_PATH), "--ledger"),
) -> None:
    """Import lot-level basis for one holding.

    Schwab exports these one position at a time. Lot detail supersedes any
    position-level basis already recorded for the same holding, which is
    what unlocks specific-lot selection and the holding period.
    """
    accounts = _cli._broker().accounts()
    known = {_cli._account_last_four(a) for a in accounts}
    try:
        resolved = account or infer_account_from_file(path, known)
    except InvestbotError as exc:
        typer.echo(f"{exc}\n  Pass --account explicitly.")
        raise typer.Exit(1)
    try:
        lots = parse_lot_details_csv(path, account=resolved, symbol=symbol)
    except InvestbotError as exc:
        typer.echo(str(exc))
        raise typer.Exit(1)
    if not lots:
        typer.echo("No lots found in that export.")
        raise typer.Exit(1)

    ticker = lots[0].symbol
    live = {
        p.symbol: p.quantity for a in accounts for p in a.positions
    }.get(ticker)

    # The export is every open lot of this holding, so it REPLACES the
    # holding's lots rather than joining them. Dropping only position-level
    # basis left lots `sync` had built in place, and since its "61.0" and
    # the export's "61" key differently, the same lot was held twice.
    with Ledger(ledger_path) as ledger:
        replaced = any(
            lot.granularity == GRANULARITY_POSITION
            for lot in ledger.lots(ticker)
            if lot.account == resolved
        )
        ledger.replace_symbol_lots(account=resolved, symbol=ticker, lots=lots)
        ledger.mark_all_applied({ticker})
        # Reconcile what the ledger now holds, not what the file said.
        total = sum(
            (lot.quantity for lot in ledger.lots(ticker) if lot.account == resolved),
            Decimal("0"),
        )

    typer.echo(f"Imported {len(lots)} lots of {ticker} for ****{resolved}.")
    if replaced:
        typer.echo("  Superseded the position-level basis for this holding.")
    if live is not None and abs(total - live) > Decimal("0.0001"):
        typer.echo(
            f"  WARNING: lots total {total:,.4f} shares but Schwab reports "
            f"{live:,.4f}. The export may be stale or partial."
        )
    else:
        typer.echo(f"  Reconciles against the live position ({total:,.4f} shares).")


@app.command()
def gains(
    ledger_path: str = typer.Option(str(DEFAULT_LEDGER_PATH), "--ledger"),
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
    min_loss: str = typer.Option("250", "--min-loss"),
    stale_ok: bool = typer.Option(
        False, "--stale-ok",
        help="Report even if the positions export predates a known fill.",
    ),
) -> None:
    """Show which gains the available capital losses can absorb.

    Once the $3,000 ordinary-income cap is used up, a harvested loss buys no
    further deduction this year -- it buys permission to realise a gain.
    This reports what that permission is worth. Places nothing.
    """
    policy = _cli._load_policy(policy_path)
    accounts = _cli._broker().accounts()
    today = _dt.date.today()
    quantities = _cli.live_quantities(accounts)

    with Ledger(ledger_path) as ledger:
        _cli._require_fresh(ledger, stale_ok)
        prices, _ = _cli.resolve_prices(
            holdings=ledger.holdings(),
            live=_cli._live_prices(accounts),
            live_quantities=quantities,
        )
        harvest_report = harvest_candidates(
            lots=ledger.lots(), prices=prices, as_of=today,
            acquisitions=ledger.acquisitions(
                since=today - _dt.timedelta(days=400)),
            min_loss=Decimal(min_loss),
            reinvesting=ledger.reinvesting_symbols(),
            hold_only=policy.hold_only,
        )
        realized = ledger.realized(since=_dt.date(today.year, 1, 1))
        summary = realized_summary(realized) if realized else None
        banked = summary.net if summary else Decimal("0")
        budget = -(harvest_report.total_harvestable + banked)
        plan = offset_plan(
            lots=ledger.lots(), prices=prices, as_of=today, budget=budget
        )

    typer.echo(f"  Harvestable losses : {harvest_report.total_harvestable:>14,.2f}")
    typer.echo(f"  Already realized   : {banked:>14,.2f}")
    typer.echo(f"  Gain budget        : {budget:>14,.2f}\n")

    if not plan.lots:
        typer.echo("No gain lots with verified basis. Import lot details first.")
        return

    typer.echo(f"{'SYMBOL':<10}{'OPENED':>12}{'QTY':>12}{'VALUE':>14}"
               f"{'GAIN':>13}{'GAIN%':>8}  TERM      FITS")
    for row in plan.lots:
        opened = row.open_date.isoformat() if row.open_date else "-"
        typer.echo(
            f"{row.symbol:<10}{opened:>12}{row.quantity:>12,.4f}"
            f"{row.market_value:>14,.2f}{row.gain:>13,.2f}"
            f"{row.gain_ratio * 100:>7.1f}%  {row.holding_period:<9} "
            f"{'yes' if row.fits_in_budget else 'no'}"
        )
    typer.echo(
        f"\n  Gain absorbed      : {plan.absorbed:>14,.2f}"
        f"\n  Capital freed      : {plan.proceeds_freed:>14,.2f}"
        f"\n  Budget unused      : {plan.remaining_budget:>14,.2f}"
    )
    typer.echo(
        "\n  Ranked by gain per dollar of proceeds: the top rows move the most"
        "\n  capital for the least taxable gain. Wash-sale rules do not apply"
        "\n  to gains. Reporting only: no order is placed by this command."
    )
    if any(row.holding_period == "unknown" for row in plan.lots):
        typer.echo(
            "\n  Rows with an unknown term have position-level basis only, so"
            "\n  they can be sold whole but not in part. Import their lot"
            "\n  details to size a partial sale."
        )



def _settle(ledger, broker, refs: dict, orders_path: str) -> None:
    unsettled = ledger.unsettled_placements()
    if not unsettled:
        return
    today = _dt.date.today()
    since = min(p.placed_at.date() for p in unsettled)
    records = []
    for last_four in sorted({p.account for p in unsettled}):
        ref = refs.get(last_four)
        if ref is not None:
            records.extend(broker.orders(ref, since=since))
    now = _dt.datetime.now(_dt.timezone.utc)
    settled = settle_placements(unsettled, records, today=today)
    for placement, status in settled:
        ledger.settle_placement(placement.order_id, status=status, settled_at=now)
        cleared = False
        if status == "FILLED" and Path(orders_path).exists():
            cleared = orderfile.remove_nearest(
                orders_path, symbol=placement.symbol, side=placement.side,
                at_least=placement.shares * placement.limit_price,
                within=placement.limit_price,
            )
        note = f"  (removed from {orders_path})" if cleared else ""
        typer.echo(
            f"  settled  {placement.symbol:<8}{status:<10}order {placement.order_id}{note}"
        )
    remaining = len(unsettled) - len(settled)
    if remaining:
        typer.echo(
            f"  {remaining} placement(s) still unsettled: the broker has not yet "
            f"reported them filled on a past day, or reports no such order."
        )


@app.command()
def sync(
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
    apply_since: str = typer.Option(
        None, "--apply-since",
        help="Apply fills on or after this date (YYYY-MM-DD) to the lot "
             "ledger. Trades before it are assumed already reflected in the "
             "imported exports.",
    ),
    realize: bool = typer.Option(
        True, "--realize/--no-realize",
        help="Close out lots for positions sold outside investbot.",
    ),
    ledger_path: str = typer.Option(str(DEFAULT_LEDGER_PATH), "--ledger"),
    orders_path: str = typer.Option(
        "orders.toml", "--orders",
        help="Orders file to clear settled placements from.",
    ),
) -> None:
    """Pull recent trades from the API and reconcile the ledger against them.

    The exports establish history the API cannot reach; the API covers the
    last 60 days exactly. Between exports this keeps the ledger current, and
    -- more importantly -- notices when it is not. A tax figure computed from
    a ledger that silently missed a sale is the failure this prevents.
    """
    broker = _cli._broker()
    accounts = broker.accounts()
    refs = {r.display_number[-4:]: r for r in broker.account_refs()}
    policy = _cli._load_policy(policy_path)
    # A sale inside an IRA or Roth is not a taxable event: it needs no basis
    # and produces no realized row. Treating it like a taxable sale reports a
    # missing-basis failure where nothing is wrong.
    sheltered = {
        a for a in policy.registrations if policy.is_tax_advantaged(a)
    }
    live = _cli.live_quantities(accounts)
    # Schwab quantifies bonds by face value in the exports and in $1,000
    # units over the API. Comparing the two is a unit trap, not drift.
    fixed_income = {
        p.symbol for a in accounts for p in a.positions
        if p.instrument.asset_type == "FIXED_INCOME"
    }

    added = 0
    with Ledger(ledger_path) as ledger:
        for account in accounts:
            last_four = _cli._account_last_four(account)
            ref = refs.get(last_four)
            if ref is None:
                continue
            # The broker clamps the window to what it can answer; Schwab
            # covers 60 days exactly, which is the most that is ever asked.
            rows = rows_from_trades(
                broker.transactions(ref, since=_dt.date.today() - _dt.timedelta(days=59)),
                account=last_four,
            )
            added += ledger.record_transactions(rows)

        typer.echo(f"Synced trades: {added} new.")

        # Settle what `place` recorded against the broker's own order list,
        # and clear each settled fill from the orders file so the file
        # empties itself. Anything still in the file after this is still owed.
        _settle(ledger, broker, refs, orders_path)

        # Apply each fill to the lot ledger. Reconciling only when a position
        # disappears misses every partial sale and every buy, and a ledger
        # that missed a trim overstates both the shares held and the loss
        # still available.
        # Gating is explicit rather than inferred. An export states the
        # holding as of its own timestamp, and the API window reaches back
        # 60 days behind it -- replaying that overlap double-counts every
        # trade the export already reflects. Only the caller knows where the
        # exports end.
        applied: list[str] = []
        closed_total = Decimal("0")
        closed_count = 0
        cutoff = _dt.date.fromisoformat(apply_since) if apply_since else None
        pending = ledger.unapplied_trades()
        if cutoff is None:
            if pending:
                typer.echo(
                    f"  {len(pending)} fills not applied to the lot ledger. "
                    f"Pass --apply-since YYYY-MM-DD to apply the ones your "
                    f"exports do not already cover."
                )
            pending = []
        else:
            pending = [(k, r) for k, r in pending if r.trade_date >= cutoff]
        for key, trade in pending:
            if trade.account in sheltered and trade.action == "Sell":
                typer.echo(
                    f"  {trade.symbol}: sold in ****{trade.account}, a "
                    f"tax-advantaged account -- no gain to realize."
                )
                applied.append(key)
                continue
            current = ledger.lots(symbol=trade.symbol)
            try:
                remaining, closed = apply_trade(lots=current, row=trade)
            except InvestbotError as exc:
                typer.echo(f"  {trade.symbol}: {exc}")
                continue
            ledger.replace_symbol_lots(
                account=trade.account, symbol=trade.symbol,
                lots=[lo for lo in remaining if lo.symbol == trade.symbol],
            )
            if closed and trade.account not in sheltered:
                ledger.record_realized(
                    closed, account=trade.account, source="computed"
                )
                closed_total += sum((c.gain_loss for c in closed), Decimal("0"))
                closed_count += len(closed)
            applied.append(key)
        ledger.mark_applied(applied)
        if applied:
            typer.echo(
                f"Applied {len(applied)} fills to the lot ledger"
                + (f"; realized {closed_total:,.2f} across {closed_count} lots."
                   if closed_count else ".")
            )

        drift = reconcile_lots(
            lots=ledger.lots(), live=live, skip=fixed_income
        )
        if not drift:
            typer.echo("Ledger reconciles against live positions.")
            return

        if fixed_income:
            typer.echo(
                f"  Skipped (API and export units differ): "
                f"{', '.join(sorted(fixed_income))}."
            )
        typer.echo("\n  Ledger disagrees with the account:")
        for row in drift:
            typer.echo(f"    {row.detail}")

        if not realize:
            typer.echo("\n  --no-realize: nothing was closed out.")
            return

        for row in drift:
            if row.live > 0:
                continue  # a partial mismatch needs a fresh lot export, not a guess
            # Only sales the lots do not already reflect. An import marks
            # every earlier trade applied because its export restates the
            # holding after them; summing those too asked for basis the
            # ledger correctly no longer holds (NUKZ, 2026-12-09).
            pending_sales = [
                (key, t) for key, t in ledger.unapplied_trades()
                if t.symbol == row.symbol and t.action == "Sell"
            ]
            sales = [t for _, t in pending_sales]
            if not sales:
                typer.echo(
                    f"\n  {row.symbol}: position gone but no sale recorded. "
                    f"Re-export lot details rather than guessing."
                )
                continue
            quantity = sum((s.quantity or Decimal("0") for s in sales), Decimal("0"))
            proceeds = sum((s.amount or Decimal("0") for s in sales), Decimal("0"))
            closed = max(s.trade_date for s in sales)
            account_of = sales[-1].account
            try:
                closed_lots = realize_sale(
                    lots=ledger.lots(symbol=row.symbol), symbol=row.symbol,
                    quantity=quantity, proceeds=proceeds, closed=closed,
                    account=account_of,
                )
            except InvestbotError as exc:
                typer.echo(f"\n  {row.symbol}: {exc}")
                continue
            ledger.record_realized(
                closed_lots, account=account_of, source="computed"
            )
            ledger.drop_lots(
                symbol=row.symbol, account=account_of, granularity="lot"
            )
            ledger.drop_lots(
                symbol=row.symbol, account=account_of, granularity="position"
            )
            ledger.mark_applied([key for key, _ in pending_sales])
            gain = sum((c.gain_loss for c in closed_lots), Decimal("0"))
            typer.echo(
                f"\n  {row.symbol}: realized {gain:,.2f} across "
                f"{len(closed_lots)} lots on {closed}."
            )
            typer.echo(
                "    Computed FIFO. If you specified lots at sale, import "
                "Schwab's realized export -- it supersedes this."
            )
