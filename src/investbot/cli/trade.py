"""Placing orders. `place` is the only command that can reach /orders."""
import datetime as _dt
import tomllib
from decimal import Decimal
from pathlib import Path

import typer

from investbot import cli as _cli
from investbot import rebalance
from investbot.audit import DEFAULT_AUDIT_PATH, AuditLog, dangling_placings, summarise
from investbot.cli import app
from investbot.ledger import DEFAULT_LEDGER_PATH, Ledger, PlacementRow
from investbot.brokers.protocol import TradableQuote
from investbot.market import StaleQuoteError, validate_quote
from investbot.orderfile import load_orders
from investbot.orders import limit_price_for
from investbot.risk import ProposedOrder
from investbot.state import state_from_account


def _execution_inputs(
    policy, policy_path: str, proposals=None, account_last4: str | None = None
) -> dict:
    """Gather everything the pipeline needs, in one place, before any decision.

    Returns the broker plus the account it will trade in: the one whose
    number ends in `account_last4`, or the largest when none is named.
    execute_orders fetches quotes, hours and open orders from the broker.
    """
    broker = _cli._broker()
    accounts = broker.accounts()
    refs = {r.account_number[-4:]: r for r in broker.account_refs()}

    if account_last4 is None:
        account = max(accounts, key=lambda a: a.balances.liquidation_value)
    else:
        account = next(
            (a for a in accounts if a.account_number[-4:] == account_last4), None
        )
        if account is None:
            typer.echo(f"No account ****{account_last4} at the broker.")
            raise typer.Exit(1)
    ref = refs.get(account.account_number[-4:])
    if ref is None:
        typer.echo("Could not resolve the account reference for the target account.")
        raise typer.Exit(1)

    if proposals is None:
        state = state_from_account(account, as_of=_dt.date.today())
        proposals = rebalance.propose(state, policy)

    return {
        "broker": broker,
        "account": account,
        "account_ref": ref,
        "proposals": proposals,
    }


def _price_for(
    request, quotes: dict[str, TradableQuote], max_age: _dt.timedelta
) -> Decimal | None:
    """The price this order will transact at, or None if it cannot be known.

    An explicit limit prices the order, so it also sizes it: sizing on the
    ask while pricing at a lower limit spends more than the notional asks
    for once the order fills.

    A missing or stale quote returns None rather than a guess. The order
    then reaches the pipeline unsized and is refused there, by the same
    staleness rule every other order is held to -- inventing a price here
    would route around it.
    """
    if request.limit is not None:
        return request.limit
    quote = quotes.get(request.symbol)
    if quote is None:
        return None
    try:
        validate_quote(quote, max_age=max_age)
    except StaleQuoteError:
        return None
    return limit_price_for(request.side, quote)


def _sized(request, quotes: dict[str, TradableQuote], max_age: _dt.timedelta) -> ProposedOrder:
    price = _price_for(request, quotes, max_age)
    return ProposedOrder(
        symbol=request.symbol,
        side=request.side,
        quantity=Decimal("0") if price is None else request.notional / price,
        estimated_price=price or Decimal("0"),
        asset_type=request.asset_type,
        limit=request.limit,
    )


@app.command()
def place(
    path: str = typer.Argument(..., help="Orders file (TOML)."),
    live: bool = typer.Option(
        False, "--live",
        help="Actually place orders. Also requires execution_enabled in risk.toml.",
    ),
    max_orders: int = typer.Option(
        1, "--max-orders", help="Cap orders placed in this run, across every account."
    ),
    account_option: str = typer.Option(
        None, "--account",
        help="Last-4 of the account for orders that do not name one. "
             "Default: the largest account.",
    ),
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
    risk_path: str = typer.Option("risk.toml", "--risk"),
    ledger_path: str = typer.Option(
        str(DEFAULT_LEDGER_PATH), "--ledger",
        help="Where placements are recorded and checked for unsettled repeats.",
    ),
) -> None:
    """Place the named orders in an orders file. Dry-run unless --live.

    The only command that may reach /orders. `execute` reports what the
    rebalancer would do; this places what a human wrote down and read back.

    Share counts are derived from a live quote at run time. A count written
    into the file would be stale by the time the file is armed.

    Each order may name an `account` (last-4); the rest go to --account or
    the largest account. One pipeline run per account, in file order.
    """
    try:
        requests = load_orders(path)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        typer.echo(f"Could not read {path}: {exc}")
        raise typer.Exit(1) from None

    if not requests:
        typer.echo(f"No orders in {path}.")
        raise typer.Exit(1)

    policy = _cli._load_policy(policy_path)
    limits = _cli.load_limits(Path(risk_path))

    # The broker's order list only knows about today. A fill from yesterday
    # still sitting in the file is placed again unless the ledger remembers
    # it; `investbot sync` is what settles the memory.
    with Ledger(ledger_path) as ledger:
        unsettled = {(p.symbol, p.side): p for p in ledger.unsettled_placements()}
    kept = []
    for request in requests:
        prior = unsettled.get((request.symbol, request.side))
        if prior is None:
            kept.append(request)
            continue
        typer.echo(
            f"  REFUSED     {request.symbol:<8}unsettled placement from "
            f"{prior.placed_at.date()} (order {prior.order_id}); run investbot sync"
        )
    if not kept:
        typer.echo("Every order in the file has an unsettled placement. Nothing to do.")
        raise typer.Exit(1)
    requests = kept

    # Group by account, first appearance first. Every account is resolved
    # before anything runs, so a typo in one order stops the whole file.
    groups: dict[str | None, list] = {}
    for request in requests:
        groups.setdefault(request.account or account_option, []).append(request)
    resolved = {
        last4: _execution_inputs(policy, policy_path, proposals=[], account_last4=last4)
        for last4 in groups
    }

    audit = AuditLog(DEFAULT_AUDIT_PATH)
    now = _dt.datetime.now(_dt.timezone.utc)
    max_age = _dt.timedelta(seconds=limits.max_quote_age_s)
    remaining = max_orders
    recorded = 0
    armed = False
    for last4, batch in groups.items():
        inputs = dict(resolved[last4])
        inputs.pop("proposals")
        account = inputs["account"]
        header_account = account.display_number

        if remaining <= 0:
            typer.echo(f"\nCAPPED - account {header_account} - run limit of "
                       f"{max_orders} orders reached before this account")
            for request in batch:
                typer.echo(f"  {'CAPPED':<12}{request.symbol:<8}not attempted")
            continue

        # Sized only once the quotes are in hand. The pipeline fetches its own
        # quotes again; this one is for turning a notional into shares.
        quotes = inputs["broker"].quotes(sorted({r.symbol for r in batch}))
        proposals = [_sized(r, quotes, max_age) for r in batch]

        report = _cli.execute_orders(
            proposals, limits=limits, live=live, max_orders=remaining,
            audit=audit, now=now, **inputs,
        )
        armed = armed or report.armed
        accepted = sum(1 for o in report.outcomes if o.status in ("placed", "would_place"))
        remaining -= accepted

        # Recorded after the pipeline returns, not inside it, so execute.py
        # stays free of the ledger. The audit log is the write-ahead record;
        # `audit --reconcile` covers the gap between a `placing` and this write.
        with Ledger(ledger_path) as ledger:
            for outcome in report.placed:
                ledger.record_placement(PlacementRow(
                    run_id=audit.run_id,
                    account=account.account_number[-4:],
                    symbol=outcome.symbol, side=outcome.side,
                    shares=outcome.shares or 0,
                    limit_price=outcome.limit_price or Decimal("0"),
                    order_id=outcome.order_id, placed_at=now,
                    status="PLACED", settled_at=None,
                ))
                recorded += 1

        if report.aborted:
            typer.echo(f"\nABORTED - account {header_account}: {report.abort_reason}")
            if recorded:
                typer.echo(f"Recorded {recorded} placement(s) made before the abort "
                           f"in {ledger_path}.")
            typer.echo(f"Audit log: {audit.path}")
            raise typer.Exit(1)

        header = "LIVE" if report.armed else "DRY RUN"
        typer.echo(f"\n{header} - account {header_account} - {path}")
        # One outcome per request, in file order, so the reason is read off
        # the same line rather than keyed by symbol -- a symbol split over
        # several lines showed the last line's reason on every one.
        for outcome, request in zip(report.outcomes, batch):
            line = f"  {outcome.status.upper():<12}{outcome.symbol:<8}{outcome.detail}"
            if outcome.order_id:
                line += f"  [order {outcome.order_id}]"
            if request.reason:
                line += f"  ({request.reason})"
            typer.echo(line)

    if not armed:
        typer.echo("\nDRY RUN: nothing was placed.")
        typer.echo("To place orders, set execution_enabled = true in risk.toml "
                   "AND pass --live.")
    if recorded:
        typer.echo(f"Recorded {recorded} placement(s) in {ledger_path}; "
                   "`investbot sync` settles them against the broker.")
    typer.echo(f"Audit log: {audit.path}")


@app.command()
def execute(
    max_orders: int = typer.Option(
        20, "--max-orders", help="Cap orders shown in this run."
    ),
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
    risk_path: str = typer.Option("risk.toml", "--risk"),
) -> None:
    """Report what the rebalancing strategy would do. Never places an order.

    Deliberately has no --live. These are bulk proposals derived from the
    policy, and nothing here has read them line by line: the strategy has no
    notion of a wash-sale deferral, so it will happily propose buying back a
    symbol harvested last week. Feed the ones you want into an orders file
    and place them with `investbot place`.
    """
    policy = _cli._load_policy(policy_path)
    limits = _cli.load_limits(Path(risk_path))
    inputs = _execution_inputs(policy, policy_path)
    proposals = inputs.pop("proposals")
    account = inputs["account"]

    audit = AuditLog(DEFAULT_AUDIT_PATH)
    report = _cli.execute_orders(
        proposals, limits=limits, live=False, max_orders=max_orders,
        audit=audit, **inputs,
    )

    if report.aborted:
        typer.echo(f"\nABORTED: {report.abort_reason}")
        typer.echo(f"Audit log: {audit.path}")
        raise typer.Exit(1)

    typer.echo(f"\nPROPOSED - account {account.display_number}")
    if not report.outcomes:
        typer.echo("  No proposed orders.")
    for outcome in report.outcomes:
        line = f"  {outcome.status.upper():<12}{outcome.symbol:<8}{outcome.detail}"
        if outcome.order_id:
            line += f"  [order {outcome.order_id}]"
        typer.echo(line)

    typer.echo("\nReporting only: `execute` cannot place an order.")
    typer.echo("To place any of these, write them into an orders file and "
               "run `investbot place <file> --live`.")
    typer.echo(f"Audit log: {audit.path}")


@app.command()
def orders() -> None:
    """Show recent orders as the broker records them."""
    broker = _cli._broker()
    since = _dt.date.today() - _dt.timedelta(days=59)
    for ref in broker.account_refs():
        found = broker.orders(ref, since=since)
        typer.echo(f"\nAccount {ref.display_number}")
        if not found:
            typer.echo("  (no orders in the last 59 days)")
            continue
        for rec in found[:20]:
            entered = rec.entered.isoformat() if rec.entered else "?"
            order_id = rec.order_id if rec.order_id is not None else "?"
            typer.echo(
                f"  {entered}  {rec.status:<10}{rec.side:<6}{rec.symbol:<8}"
                f"{rec.quantity:>10,.4f}  [order {order_id}]"
            )


@app.command()
def audit(
    reconcile: bool = typer.Option(
        False, "--reconcile",
        help="Match every dangling `placing` and every recent broker order "
             "against the other side.",
    ),
    since: int = typer.Option(7, "--since", help="Days of broker orders to reconcile."),
    audit_path: str = typer.Option(str(DEFAULT_AUDIT_PATH), "--audit-path"),
) -> None:
    """List execution runs from the audit log; --reconcile closes the gap.

    A `placing` with no `placed` is the ambiguous-outcome case: the run
    aborted without learning whether the order exists. Reconciling asks the
    broker. The reverse -- a broker order with no `placed` record -- is an
    order that did not come through investbot, which is worth knowing too.
    """
    records = AuditLog(Path(audit_path).expanduser()).read()
    runs = summarise(records)
    if not runs:
        typer.echo(f"No runs in {audit_path}.")
        return

    typer.echo(f"{'RUN':<14}{'STARTED':<26}{'ARMED':<7}{'PLACED':>7}{'REFUSED':>8}"
               f"{'DANGLING':>9}  RESULT")
    for run in runs:
        result = f"ABORTED: {run.abort_reason}" if run.aborted else "ok"
        typer.echo(
            f"{run.run_id:<14}{run.started.isoformat(timespec='seconds'):<26}"
            f"{'yes' if run.armed else 'no':<7}{run.placed:>7}{run.refused:>8}"
            f"{run.dangling:>9}  {result}"
        )
    if not reconcile:
        if any(r.dangling for r in runs):
            typer.echo("\nDangling placings found. Run `investbot audit --reconcile`.")
        return

    broker = _cli._broker()
    today = _dt.date.today()
    dangling = dangling_placings(records)
    earliest = min(
        [_dt.datetime.fromisoformat(d["at"]).date() for d in dangling]
        + [today - _dt.timedelta(days=since)]
    )
    at_broker = []
    for ref in broker.account_refs():
        at_broker.extend(broker.orders(ref, since=earliest))

    problems = 0
    audited_ids = {r.get("order_id") for r in records if r.get("event") == "placed"}
    typer.echo("")
    for d in dangling:
        placed_on = _dt.datetime.fromisoformat(d["at"]).date()
        match = next(
            (o for o in at_broker
             if o.symbol == d.get("symbol") and o.side == d.get("side")
             and (d.get("shares") is None or o.quantity == Decimal(str(d["shares"])))
             and (o.entered is None or o.entered >= placed_on)),
            None,
        )
        if match is not None:
            # Resolved means the broker has it; it is investbot's order after all.
            audited_ids.add(match.order_id)
            typer.echo(
                f"AMBIGUOUS RESOLVED:   run {d['run_id']} {d.get('symbol')} exists at "
                f"the broker as order {match.order_id} ({match.status})"
            )
        else:
            problems += 1
            typer.echo(
                f"AMBIGUOUS UNRESOLVED: run {d['run_id']} {d.get('symbol')} -- no "
                f"matching order at the broker; check manually"
            )

    window = today - _dt.timedelta(days=since)
    for o in at_broker:
        if o.entered is not None and o.entered < window:
            continue
        if o.order_id in audited_ids:
            continue
        problems += 1
        typer.echo(
            f"UNAUDITED:            order {o.order_id} {o.symbol} {o.side} "
            f"{o.quantity:,.4f} ({o.status}) placed outside investbot"
        )

    if problems:
        typer.echo(f"\n{problems} item(s) need a person.")
        raise typer.Exit(1)
    typer.echo("Audit log and broker record reconciled.")
