"""Issuer-level exposure through every fund, via EDGAR N-PORT filings."""
from decimal import Decimal

import typer

from investbot import cli as _cli
from investbot import edgar
from investbot import lookthrough as lookthrough_
from investbot.cli import app
from investbot.errors import InvestbotError
from investbot.funds import FOSSIL_PROXY_CAVEAT, sector_exposure
from investbot.lookthrough import SUBSTANTIAL_IDENTITY_CAVEAT


@app.command(name="sector-exposure")
def sector_exposure_command() -> None:
    """Look-through sector weights across every account."""
    holdings: dict[str, Decimal] = {}
    total = Decimal("0")
    for account in _cli._client().get_accounts():
        for position in account.positions:
            holdings[position.symbol] = (
                holdings.get(position.symbol, Decimal("0")) + position.market_value
            )
            total += position.market_value

    if total == Decimal("0"):
        typer.echo("No positions.")
        return

    weights = {symbol: float(value / total) for symbol, value in holdings.items()}
    exposure = sector_exposure(weights, _cli.profiles(list(weights)))

    typer.echo("\nLook-through sector exposure")
    typer.echo(f"  {'SECTOR':<24}{'% PORTFOLIO':>13}{'% OF COVERED':>14}")
    for sector, share in exposure.sectors.items():
        typer.echo(
            f"  {sector:<24}{share * 100:>12.2f}%"
            f"{exposure.share_of_covered(sector) * 100:>13.1f}%"
        )

    typer.echo(f"\n  Coverage: {exposure.coverage * 100:.0f}% of the portfolio "
               "reports sector data.")
    if exposure.uncovered:
        typer.echo(f"  No sector data: {', '.join(sorted(exposure.uncovered))}")
        typer.echo("  (bonds, metals, currency and cash report none)")
    typer.echo(f"\n* {FOSSIL_PROXY_CAVEAT}")


def _portfolio_weights(policy) -> tuple[dict[str, float], dict[str, Decimal]]:
    """Symbol -> fraction of the whole portfolio, across every account.

    The Decimal/float boundary is crossed here, as it is in
    sector_exposure_command: values are money, weights are statistics.
    """
    values: dict[str, Decimal] = {}
    total = Decimal("0")
    for account in _cli._client().get_accounts():
        for position in account.positions:
            values[position.symbol] = (
                values.get(position.symbol, Decimal("0")) + position.market_value
            )
            total += position.market_value
    if total == Decimal("0"):
        return {}, {}
    return {s: float(v / total) for s, v in values.items()}, values


def _resolve_holdings(symbols) -> tuple[dict, dict[str, str]]:
    """Fetch what we can and record WHY each gap is a gap.

    A symbol that cannot be resolved is never silently dropped: an absent
    fund and a fund holding nothing must not look the same.
    """
    funds, reasons = {}, {}
    for symbol in sorted(symbols):
        try:
            funds[symbol] = edgar.fetch_holdings(symbol)
        except InvestbotError as exc:
            reasons[symbol] = str(exc)
    return funds, reasons


@app.command()
def lookthrough(
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
    top: int = typer.Option(25, "--top", help="How many issuers to list."),
) -> None:
    """True issuer-level exposure, seeing through every fund."""
    policy = _cli._load_policy(policy_path)
    weights, _ = _portfolio_weights(policy)
    if not weights:
        typer.echo("No positions.")
        return

    single = getattr(policy, "single_asset", {}) or {}
    funds, reasons = _resolve_holdings(set(weights) - set(single))
    result = lookthrough_.build(weights, funds, single_asset=single, reasons=reasons)

    typer.echo("\nLook-through issuer exposure")
    typer.echo(f"  {'ISSUER':<38}{'% PORTFOLIO':>13}  VIA")
    for key, weight in list(result.issuers.items())[:top]:
        label = result.labels.get(key, key)[:36]
        via = ", ".join(result.contributors.get(key, ()))
        typer.echo(f"  {label:<38}{weight * 100:>12.2f}%  {via}")

    typer.echo(f"\n  Effective number of issuers: {result.effective_n():.1f}")
    typer.echo(f"  {result.report.describe()}")
    if result.countries:
        top_countries = ", ".join(
            f"{code} {share * 100:.1f}%"
            for code, share in list(result.countries.items())[:8]
        )
        typer.echo(f"  Country: {top_countries}")
        typer.echo(
            f"  Country data covers {result.country_coverage * 100:.0f}% "
            "of the portfolio."
        )


@app.command()
def overlap(
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
) -> None:
    """How much of each pair of funds is the same issuers at the same weights."""
    policy = _cli._load_policy(policy_path)
    weights, _ = _portfolio_weights(policy)
    single = getattr(policy, "single_asset", {}) or {}
    funds, _reasons = _resolve_holdings(set(weights) - set(single))

    if len(funds) < 2:
        typer.echo("No fund holdings resolved; nothing to compare.")
        return

    matrix = lookthrough_.overlap_matrix(funds)
    typer.echo("\nPairwise holdings overlap")
    typer.echo(f"  {'PAIR':<20}{'OVERLAP':>9}")
    for (first, second), value in sorted(
        matrix.items(), key=lambda kv: kv[1], reverse=True
    ):
        typer.echo(f"  {first + ' / ' + second:<20}{value * 100:>8.1f}%")

    typer.echo(f"\n* {SUBSTANTIAL_IDENTITY_CAVEAT}")
