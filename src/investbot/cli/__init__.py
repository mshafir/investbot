"""Command line interface.

This package is the hub: `app`, the shared helpers every subcommand module
reaches for, and the third-party names tests monkeypatch. The commands
themselves live one subsystem per module (auth, inspect, backtest,
lookthrough, tax, trade, plan) so a change to trading cannot hide in a
diff of inspection code.
"""
import typer
from pydantic import ValidationError

from decimal import Decimal
from pathlib import Path

# Names below that this module does not call itself are re-exported on
# purpose: subcommand modules read them as `_cli.<name>` at call time so a
# test can patch them in one place.
from ..brokers import authorize, load_broker  # noqa: F401
from ..config import load_settings
from ..errors import InvestbotError, StaleLedgerError
from ..execute import execute_orders  # noqa: F401
from ..funds import profiles  # noqa: F401
from ..policy import load_policy
from ..risk import load_limits  # noqa: F401
from ..substitutes import find as find_substitutes  # noqa: F401
from ..yahoo import fetch_adjusted_closes  # noqa: F401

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


def _broker():
    """The configured Broker, turning investbot errors into clean CLI exits.

    Which connector this is comes from Settings.broker; no command names one.
    """
    try:
        return load_broker(_settings())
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


def _require_fresh(ledger, stale_ok: bool) -> None:
    """Refuse a tax figure on an export older than a known fill, unless the
    caller asked to see it anyway -- loudly."""
    try:
        ledger.assert_fresh()
    except StaleLedgerError as exc:
        if not stale_ok:
            typer.echo(str(exc))
            raise typer.Exit(1)
        typer.echo(f"WARNING: {exc}\n")


# Subcommand modules register themselves on `app`. Imported last so every
# shared helper above is defined when they look it up.
from . import auth  # noqa: E402,F401
from . import inspect  # noqa: E402,F401
from . import backtest  # noqa: E402,F401
from . import lookthrough  # noqa: E402,F401
from . import tax  # noqa: E402,F401
from . import trade  # noqa: E402,F401
from . import plan  # noqa: E402,F401
