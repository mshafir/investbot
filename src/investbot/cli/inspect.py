"""Read-only inspection: what the account holds and how far it has drifted."""
import datetime as _dt
from decimal import Decimal

import typer

from investbot import cli as _cli
from investbot import rebalance
from investbot.analytics import allocation_by_asset_type, allocation_by_symbol, cash_drag
from investbot.cli import app
from investbot.funds import (
    FOSSIL_PROXY_CAVEAT,
    weighted_expense_ratio,
    weighted_fossil_proxy,
)
from investbot.lookthrough import SUBSTANTIAL_IDENTITY_CAVEAT
from investbot.state import state_from_account


@app.command()
def positions() -> None:
    """List holdings across all linked accounts."""
    broker = _cli._broker()
    for account in broker.accounts():
        typer.echo(f"\nAccount {account.display_number} ({account.account_type})")
        if not account.positions:
            typer.echo("  (no positions)")
            continue
        typer.echo(f"  {'SYMBOL':<10}{'QTY':>14}{'VALUE':>16}{'UNREAL P/L':>16}")
        for position in sorted(
            account.positions, key=lambda p: p.market_value, reverse=True
        ):
            typer.echo(
                f"  {position.symbol:<10}{position.quantity:>14,.4f}"
                f"{position.market_value:>16,.2f}"
                + (f"{position.unrealized_pl:>16,.2f}"
                   if position.unrealized_pl is not None else f"{'n/a':>16}")
            )


@app.command()
def balances() -> None:
    """Show cash, equity, and buying power per account."""
    broker = _cli._broker()
    for account in broker.accounts():
        balance = account.balances
        typer.echo(f"\nAccount {account.display_number} ({account.account_type})")
        typer.echo(f"  Liquidation value : {balance.liquidation_value:>16,.2f}")
        typer.echo(f"  Cash balance      : {balance.cash_balance:>16,.2f}")
        typer.echo(f"  Buying power      : {balance.buying_power:>16,.2f}")
        typer.echo(f"  Cash drag         : {cash_drag(account) * 100:>15.2f}%")


@app.command()
def allocation() -> None:
    """Show allocation by symbol and by asset type."""
    broker = _cli._broker()
    for account in broker.accounts():
        typer.echo(f"\nAccount {account.display_number}")
        by_symbol = allocation_by_symbol(account.positions)
        if not by_symbol:
            typer.echo("  (no positions)")
            continue
        typer.echo("  By symbol:")
        for symbol, fraction in sorted(
            by_symbol.items(), key=lambda kv: kv[1], reverse=True
        ):
            typer.echo(f"    {symbol:<12}{fraction * 100:>8.2f}%")
        typer.echo("  By asset type:")
        for asset_type, fraction in sorted(
            allocation_by_asset_type(account.positions).items(),
            key=lambda kv: kv[1],
            reverse=True,
        ):
            typer.echo(f"    {asset_type:<24}{fraction * 100:>8.2f}%")


@app.command()
def quotes(symbols: list[str] = typer.Argument(..., help="Ticker symbols")) -> None:
    """Fetch live tradable quotes. Requires the Market Data entitlement."""
    found = _cli._broker().quotes(symbols)
    typer.echo(f"{'SYMBOL':<10}{'BID':>12}{'ASK':>12}{'MID':>12}{'SPREAD':>9}  AS OF")
    for symbol in symbols:
        quote = found.get(symbol)
        if quote is None:
            typer.echo(f"{symbol:<10}{'no quote':>12}")
            continue
        typer.echo(
            f"{quote.symbol:<10}{quote.bid:>12,.2f}{quote.ask:>12,.2f}"
            f"{quote.mid:>12,.2f}{quote.spread_bp:>7.1f}bp"
            f"  {quote.quote_time.isoformat(timespec='seconds')}"
        )


@app.command()
def drift(policy_path: str = typer.Option("portfolio.toml", "--policy")) -> None:
    """Show how far each asset class has drifted from its target."""
    policy = _cli._load_policy(policy_path)
    for account in _cli._broker().accounts():
        state = state_from_account(account, as_of=_dt.date.today())
        if state.total_value() == Decimal("0"):
            continue
        typer.echo(f"\nAccount {account.display_number}")
        typer.echo(f"  {'CLASS':<14}{'CURRENT':>10}{'TARGET':>10}{'DRIFT':>10}")
        weights = state.class_weights(policy)
        for name, drifted in rebalance.drift(state, policy).items():
            typer.echo(
                f"  {name:<14}{weights[name] * 100:>9.1f}%"
                f"{policy.target_of(name) * 100:>9.1f}%{drifted * 100:>+9.1f}%"
            )


@app.command()
def expenses(policy_path: str = typer.Option("portfolio.toml", "--policy")) -> None:
    """Expense ratios and the fossil-fuel proxy for current holdings."""
    for account in _cli._broker().accounts():
        if not account.positions:
            continue
        total = sum((p.market_value for p in account.positions), Decimal("0"))
        if total == Decimal("0"):
            continue
        weights = {p.symbol: float(p.market_value / total) for p in account.positions}
        found = _cli.profiles(list(weights))

        typer.echo(f"\nAccount {account.display_number}")
        typer.echo(f"  {'SYMBOL':<12}{'WEIGHT':>9}{'EXPENSE':>10}{'ENERGY*':>10}")
        for p in sorted(found, key=lambda p: weights[p.symbol], reverse=True):
            expense = f"{p.expense_ratio:.2f}%" if p.expense_ratio is not None else "n/a"
            fossil = f"{p.fossil_proxy * 100:.2f}%" if p.fossil_proxy is not None else "n/a"
            typer.echo(
                f"  {p.symbol:<12}{weights[p.symbol] * 100:>8.1f}%{expense:>10}{fossil:>10}"
            )
        blended = weighted_expense_ratio(weights, found)
        blended_fossil = weighted_fossil_proxy(weights, found)
        if blended is not None:
            typer.echo(f"  Blended expense ratio: {blended:.3f}%")
        if blended_fossil is not None:
            typer.echo(f"  Blended energy proxy : {blended_fossil * 100:.2f}%")
    typer.echo(f"\n* {FOSSIL_PROXY_CAVEAT}")


@app.command()
def substitutes(
    symbol: str = typer.Argument(..., help="Holding to find alternatives for"),
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
) -> None:
    """Find cheaper, similarly-behaved alternatives to a holding."""
    policy = _cli._load_policy(policy_path)
    # hold_only symbols are never traded, so they are not substitution
    # candidates -- and Treasury CUSIPs are unquotable in every source, which
    # made including them crash the whole command. Money market funds report
    # 0% price return, so they cannot be correlated either.
    excluded = policy.hold_only | policy.cash_equivalents
    universe = sorted(
        ((set(policy.symbols()) | set(policy.candidates)) - excluded) | {symbol}
    )

    position_value, registration = 0.0, "taxable"
    for account in _cli._broker().accounts():
        for position in account.positions:
            if position.symbol == symbol:
                position_value = float(position.market_value)
                registration = policy.registration_of(_cli._account_last_four(account))

    fund_holdings, _reasons = _cli.lookthrough._resolve_holdings(universe)
    found = _cli.find_substitutes(
        symbol,
        closes=_cli.fetch_adjusted_closes(universe),
        profiles_=_cli.profiles(universe),
        position_value=position_value,
        registration=registration,
        holdings=fund_holdings,
    )
    if not found:
        typer.echo(f"No cheaper, correlated alternative to {symbol} in the universe.")
        return

    typer.echo(
        f"\nAlternatives to {symbol} (position ${position_value:,.0f}, {registration}):"
    )
    typer.echo(
        f"  {'SYMBOL':<10}{'CORR':>7}{'OVERLAP':>9}{'EXP D':>9}"
        f"{'$/YR':>10}{'ENERGY D':>10}"
    )
    for s in found:
        fossil = f"{s.fossil_delta * 100:+.2f}%" if s.fossil_delta is not None else "n/a"
        shared = f"{s.overlap * 100:.0f}%" if s.overlap is not None else "unknown"
        typer.echo(
            f"  {s.symbol:<10}{s.correlation:>7.3f}{shared:>9}"
            f"{s.expense_delta:>+8.2f}%{s.annual_saving:>10,.0f}{fossil:>10}"
        )
    typer.echo(f"\n  {found[0].tax_note}")
    typer.echo(f"\n* {SUBSTANTIAL_IDENTITY_CAVEAT}")
    typer.echo(f"\n* {FOSSIL_PROXY_CAVEAT}")
