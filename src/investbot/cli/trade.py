"""Placing orders. `place` is the only command that can reach /orders."""
import datetime as _dt
import tomllib
from decimal import Decimal
from pathlib import Path

import typer

from investbot import cli as _cli
from investbot import rebalance
from investbot.audit import DEFAULT_AUDIT_PATH, AuditLog
from investbot.cli import app
from investbot.market import MARKET_HOURS_PATH, StaleQuoteError, tradable_quote
from investbot.orderfile import load_orders
from investbot.orders import limit_price_for
from investbot.risk import ProposedOrder
from investbot.state import state_from_account


def _execution_inputs(policy, policy_path: str, proposals=None) -> dict:
    """Gather everything the pipeline needs, in one place, before any decision.

    Fetching up front keeps execute_orders free of I/O and therefore testable.
    """
    from ..brokers.schwab.auth import session_of
    from ..brokers.schwab.transport import get_json

    session = session_of(_cli.load_client(_cli._settings()))
    client = _cli._client()

    accounts = client.get_accounts()
    hash_by_last_four = {
        r.account_number[-4:]: r.hash_value for r in client.get_account_refs()
    }

    # Targets the largest account. Multi-account execution is out of scope for
    # v1, so the choice is made here and named in the output rather than hidden.
    account = max(accounts, key=lambda a: a.balances.liquidation_value)
    account_hash = hash_by_last_four.get(account.account_number[-4:])
    if account_hash is None:
        typer.echo("Could not resolve the account hash for the target account.")
        raise typer.Exit(1)

    if proposals is None:
        state = state_from_account(account, as_of=_dt.date.today())
        proposals = rebalance.propose(state, policy)

    symbols = sorted({p.symbol for p in proposals})
    quotes = (
        get_json(session, "/marketdata/v1/quotes", {"symbols": ",".join(symbols)})
        if symbols else {}
    )
    return {
        "session": session,
        "account": account,
        "account_hash": account_hash,
        "quotes": quotes,
        "market_hours": get_json(session, MARKET_HOURS_PATH, {"markets": "equity"}),
        "open_orders": client.get_orders(account_hash),
        "proposals": proposals,
    }


def _price_for(request, quotes: dict, max_age: _dt.timedelta) -> Decimal | None:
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
    entry = quotes.get(request.symbol)
    if entry is None:
        return None
    try:
        quote = tradable_quote(request.symbol, entry, max_age=max_age)
    except StaleQuoteError:
        return None
    return limit_price_for(request.side, quote)


def _sized(request, quotes: dict, max_age: _dt.timedelta) -> ProposedOrder:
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
        1, "--max-orders", help="Cap orders placed in this run."
    ),
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
    risk_path: str = typer.Option("risk.toml", "--risk"),
) -> None:
    """Place the named orders in an orders file. Dry-run unless --live.

    The only command that may reach /orders. `execute` reports what the
    rebalancer would do; this places what a human wrote down and read back.

    Share counts are derived from a live quote at run time. A count written
    into the file would be stale by the time the file is armed.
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

    # Sized only once the quotes are in hand; these carry the symbols so
    # _execution_inputs knows what to fetch.
    stubs = [
        ProposedOrder(symbol=r.symbol, side=r.side, quantity=Decimal("0"),
                      estimated_price=Decimal("0"), asset_type=r.asset_type)
        for r in requests
    ]
    inputs = _execution_inputs(policy, policy_path, proposals=stubs)
    inputs.pop("proposals")
    account = inputs["account"]
    max_age = _dt.timedelta(seconds=limits.max_quote_age_s)
    proposals = [_sized(r, inputs["quotes"], max_age) for r in requests]

    audit = AuditLog(DEFAULT_AUDIT_PATH)
    report = _cli.execute_orders(
        proposals, limits=limits, live=live, max_orders=max_orders,
        audit=audit, **inputs,
    )

    if report.aborted:
        typer.echo(f"\nABORTED: {report.abort_reason}")
        typer.echo(f"Audit log: {audit.path}")
        raise typer.Exit(1)

    header = "LIVE" if report.armed else "DRY RUN"
    typer.echo(f"\n{header} - account {account.display_number} - {path}")
    reasons = {r.symbol: r.reason for r in requests}
    for outcome in report.outcomes:
        line = f"  {outcome.status.upper():<12}{outcome.symbol:<8}{outcome.detail}"
        if outcome.order_id:
            line += f"  [order {outcome.order_id}]"
        if reasons.get(outcome.symbol):
            line += f"  ({reasons[outcome.symbol]})"
        typer.echo(line)

    if not report.armed:
        typer.echo("\nDRY RUN: nothing was placed.")
        typer.echo("To place orders, set execution_enabled = true in risk.toml "
                   "AND pass --live.")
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
    """Show recent orders as Schwab records them."""
    client = _cli._client()
    for ref in client.get_account_refs():
        found = client.get_orders(ref.hash_value)
        typer.echo(f"\nAccount {ref.display_number}")
        if not found:
            typer.echo("  (no orders in the last 59 days)")
            continue
        for entry in found[:20]:
            leg = (entry.get("orderLegCollection") or [{}])[0]
            symbol = (leg.get("instrument") or {}).get("symbol", "?")
            typer.echo(
                f"  {str(entry.get('enteredTime', '?'))[:10]}  "
                f"{entry.get('status', '?'):<12}{leg.get('instruction', '?'):<6}"
                f"{symbol:<8}{leg.get('quantity', '?')}"
            )
