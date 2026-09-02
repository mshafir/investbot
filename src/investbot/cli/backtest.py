"""Compare rebalancing triggers over dividend-adjusted history."""
from decimal import Decimal

import typer

from investbot import cli as _cli
from investbot import simulate
from investbot.cli import app
from investbot.history import build_history


@app.command()
def backtest(
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
    initial: float = typer.Option(100000.0, "--initial", help="Starting cash"),
) -> None:
    """Compare rebalancing policies over dividend-adjusted history."""
    policy = _cli._load_policy(policy_path)
    symbols = list(policy.symbols())
    typer.echo(f"Fetching history for {len(symbols)} symbols...")

    closes = _cli.fetch_adjusted_closes(symbols)
    history, coverage = build_history(
        symbols, policy=policy, cash_yields=policy.cash_yields, closes=closes
    )
    typer.echo(f"\nWindow: {coverage.describe()}\n")

    results = simulate.compare(history, policy, initial_cash=Decimal(str(initial)))
    typer.echo(
        f"  {'POLICY':<12}{'TOTAL':>9}{'ANNUAL':>9}{'VOL':>8}{'MAXDD':>9}{'TURN':>8}"
    )
    for result in sorted(
        results, key=lambda r: r.metrics["annualized_return"], reverse=True
    ):
        m = result.metrics
        typer.echo(
            f"  {result.label:<12}{m['total_return'] * 100:>8.1f}%"
            f"{m['annualized_return'] * 100:>8.1f}%{m['volatility'] * 100:>7.1f}%"
            f"{m['max_drawdown'] * 100:>8.1f}%{m['turnover'] * 100:>7.1f}%"
        )
    typer.echo(
        "\nHistorical comparison only. Past policy ranking does not predict future ranking."
    )
