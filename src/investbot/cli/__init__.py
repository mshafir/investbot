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


@app.command()
def auth(
    manual: bool = typer.Option(
        False,
        "--manual",
        help="Copy-paste flow for headless/SSH sessions with no local browser.",
    )
) -> None:
    """Authorize with Schwab. Resets the 7-day token clock."""
    settings = _settings()
    try:
        client = login_manual(settings) if manual else login(settings)
    except InvestbotError as exc:
        typer.echo(f"Authorization failed: {exc}")
        raise typer.Exit(1)
    status = token_status(client)
    typer.echo(f"Authorized. Token expires {status.expires_at.isoformat()}.")


@app.command()
def init() -> None:
    """Copy the example configs into place. Never overwrites.

    portfolio.toml, risk.toml and orders.toml are gitignored because they
    name real holdings; the file this would overwrite is the one with the
    real holdings in it.
    """
    import shutil

    pairs = [(f"{n}.example.toml", f"{n}.toml") for n in ("portfolio", "risk", "orders")]
    pairs.append((".env.example", ".env"))

    missing = [src for src, _ in pairs if src != ".env.example" and not Path(src).exists()]
    if missing:
        typer.echo("Not a complete checkout -- missing: " + ", ".join(missing))
        raise typer.Exit(1)

    for src, dst in pairs:
        if not Path(src).exists():
            continue
        if Path(dst).exists():
            typer.echo(f"  kept     {dst}  (already exists; not overwritten)")
            continue
        shutil.copyfile(src, dst)
        typer.echo(f"  created  {dst}")

    Path("data").mkdir(exist_ok=True)
    typer.echo("  created  data/  (ledger lives here; gitignored)")

    typer.echo(
        "\nNext:\n"
        "  1. Put your Schwab app key and secret in .env\n"
        "  2. investbot auth          -- one-time browser login; token lasts 7 days\n"
        "  3. Edit portfolio.toml     -- your classes, targets and goals\n"
        "  4. investbot positions     -- confirm it can see your accounts\n"
        "  5. Read docs/SAFETY.md before touching risk.toml"
    )


@app.command()
def token() -> None:
    """Report how much life the refresh token has left."""
    settings = _settings()
    try:
        client = load_client(settings)
    except InvestbotError as exc:
        typer.echo(str(exc))
        raise typer.Exit(1)

    status = token_status(client)
    typer.echo(f"Token: {status.describe()}")
    typer.echo(f"Expires: {status.expires_at.isoformat()}")
    if status.is_expired:
        raise typer.Exit(1)


def _client():
    """Build a client, turning investbot errors into clean CLI exits."""
    try:
        return InvestbotClient.from_settings(_settings())
    except InvestbotError as exc:
        typer.echo(str(exc))
        raise typer.Exit(1)


@app.command()
def positions() -> None:
    """List holdings across all linked accounts."""
    client = _client()
    for account in client.get_accounts():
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
    client = _client()
    for account in client.get_accounts():
        balance = account.balances
        typer.echo(f"\nAccount {account.display_number} ({account.account_type})")
        typer.echo(f"  Liquidation value : {balance.liquidation_value:>16,.2f}")
        typer.echo(f"  Cash balance      : {balance.cash_balance:>16,.2f}")
        typer.echo(f"  Buying power      : {balance.buying_power:>16,.2f}")
        typer.echo(f"  Cash drag         : {cash_drag(account) * 100:>15.2f}%")


@app.command()
def allocation() -> None:
    """Show allocation by symbol and by asset type."""
    client = _client()
    for account in client.get_accounts():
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
    """Fetch live quotes. Requires the Market Data entitlement."""
    client = _client()
    for quote in client.get_quotes(symbols):
        typer.echo(
            f"{quote.symbol:<10}{quote.last_price:>12,.2f}"
            f"{quote.net_percent_change:>9.2f}%"
        )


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


@app.command()
def drift(policy_path: str = typer.Option("portfolio.toml", "--policy")) -> None:
    """Show how far each asset class has drifted from its target."""
    policy = _load_policy(policy_path)
    for account in _client().get_accounts():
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
def backtest(
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
    initial: float = typer.Option(100000.0, "--initial", help="Starting cash"),
) -> None:
    """Compare rebalancing policies over dividend-adjusted history."""
    policy = _load_policy(policy_path)
    symbols = list(policy.symbols())
    typer.echo(f"Fetching history for {len(symbols)} symbols...")

    closes = fetch_adjusted_closes(symbols)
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


@app.command()
def expenses(policy_path: str = typer.Option("portfolio.toml", "--policy")) -> None:
    """Expense ratios and the fossil-fuel proxy for current holdings."""
    for account in _client().get_accounts():
        if not account.positions:
            continue
        total = sum((p.market_value for p in account.positions), Decimal("0"))
        if total == Decimal("0"):
            continue
        weights = {p.symbol: float(p.market_value / total) for p in account.positions}
        found = profiles(list(weights))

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
    policy = _load_policy(policy_path)
    # hold_only symbols are never traded, so they are not substitution
    # candidates -- and Treasury CUSIPs are unquotable in every source, which
    # made including them crash the whole command. Money market funds report
    # 0% price return, so they cannot be correlated either.
    excluded = policy.hold_only | policy.cash_equivalents
    universe = sorted(
        ((set(policy.symbols()) | set(policy.candidates)) - excluded) | {symbol}
    )

    position_value, registration = 0.0, "taxable"
    for account in _client().get_accounts():
        for position in account.positions:
            if position.symbol == symbol:
                position_value = float(position.market_value)
                registration = policy.registration_of(_account_last_four(account))

    fund_holdings, _reasons = _resolve_holdings(universe)
    found = find_substitutes(
        symbol,
        closes=fetch_adjusted_closes(universe),
        profiles_=profiles(universe),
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


def _execution_inputs(policy, policy_path: str, proposals=None) -> dict:
    """Gather everything the pipeline needs, in one place, before any decision.

    Fetching up front keeps execute_orders free of I/O and therefore testable.
    """
    from ..auth import load_client, session_of
    from ..transport import get_json

    session = session_of(load_client(_settings()))
    client = _client()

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

    policy = _load_policy(policy_path)
    limits = load_limits(Path(risk_path))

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
    report = execute_orders(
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
    policy = _load_policy(policy_path)
    limits = load_limits(Path(risk_path))
    inputs = _execution_inputs(policy, policy_path)
    proposals = inputs.pop("proposals")
    account = inputs["account"]

    audit = AuditLog(DEFAULT_AUDIT_PATH)
    report = execute_orders(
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
    client = _client()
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


@app.command(name="sector-exposure")
def sector_exposure_command() -> None:
    """Look-through sector weights across every account."""
    holdings: dict[str, Decimal] = {}
    total = Decimal("0")
    for account in _client().get_accounts():
        for position in account.positions:
            holdings[position.symbol] = (
                holdings.get(position.symbol, Decimal("0")) + position.market_value
            )
            total += position.market_value

    if total == Decimal("0"):
        typer.echo("No positions.")
        return

    weights = {symbol: float(value / total) for symbol, value in holdings.items()}
    exposure = sector_exposure(weights, profiles(list(weights)))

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
    for account in _client().get_accounts():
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
    policy = _load_policy(policy_path)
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
    policy = _load_policy(policy_path)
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
    client = _client()
    accounts = client.get_accounts()
    known = {_account_last_four(a) for a in accounts}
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
            (a for a in accounts if _account_last_four(a) == resolved), None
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
            f"{lot.open_date.isoformat():>12}{lot.quantity:>14,.4f}"
            f"{lot.cost_per_share:>12,.4f}{lot.cost_basis:>14,.2f}"
            f"  {lot.confidence}"
        )


@app.command()
def harvest(
    min_loss: str = typer.Option("100", "--min-loss", help="Ignore losses below this"),
    ledger_path: str = typer.Option(str(DEFAULT_LEDGER_PATH), "--ledger"),
    policy_path: str = typer.Option("portfolio.toml", "--policy"),
) -> None:
    """Report tax-loss harvest candidates. Never places an order."""
    policy = _load_policy(policy_path)
    accounts = _client().get_accounts()
    today = _dt.date.today()
    quantities = live_quantities(accounts)
    tax_advantaged = {
        acct for acct in policy.registrations if policy.is_tax_advantaged(acct)
    }

    with Ledger(ledger_path) as ledger:
        prices, mismatched = resolve_prices(
            holdings=ledger.holdings(),
            live=_live_prices(accounts),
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
            scope=tuple(sorted(_account_last_four(a) for a in accounts)),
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
    client = _client()
    accounts = client.get_accounts()
    known = {_account_last_four(a) for a in accounts}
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
        # The export restates each holding in full, so any older record for
        # these symbols is superseded rather than added to.
        for lot in fresh:
            ledger.drop_lots(
                symbol=lot.symbol, account=resolved,
                granularity=GRANULARITY_POSITION,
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
    client = _client()
    known = {_account_last_four(a) for a in client.get_accounts()}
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
    accounts = _client().get_accounts()
    known = {_account_last_four(a) for a in accounts}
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
    total = sum(lot.quantity for lot in lots)

    with Ledger(ledger_path) as ledger:
        replaced = ledger.drop_lots(
            symbol=ticker, account=resolved, granularity=GRANULARITY_POSITION
        )
        ledger.record_lots(lots)
        ledger.mark_all_applied({ticker})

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
) -> None:
    """Show which gains the available capital losses can absorb.

    Once the $3,000 ordinary-income cap is used up, a harvested loss buys no
    further deduction this year -- it buys permission to realise a gain.
    This reports what that permission is worth. Places nothing.
    """
    policy = _load_policy(policy_path)
    accounts = _client().get_accounts()
    today = _dt.date.today()
    quantities = live_quantities(accounts)

    with Ledger(ledger_path) as ledger:
        prices, _ = resolve_prices(
            holdings=ledger.holdings(),
            live=_live_prices(accounts),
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
) -> None:
    """Pull recent trades from the API and reconcile the ledger against them.

    The exports establish history the API cannot reach; the API covers the
    last 60 days exactly. Between exports this keeps the ledger current, and
    -- more importantly -- notices when it is not. A tax figure computed from
    a ledger that silently missed a sale is the failure this prevents.
    """
    client = _client()
    accounts = client.get_accounts()
    hashes = {r.display_number[-4:]: r.hash_value for r in client.get_account_refs()}
    policy = _load_policy(policy_path)
    # A sale inside an IRA or Roth is not a taxable event: it needs no basis
    # and produces no realized row. Treating it like a taxable sale reports a
    # missing-basis failure where nothing is wrong.
    sheltered = {
        a for a in policy.registrations if policy.is_tax_advantaged(a)
    }
    live = live_quantities(accounts)
    # Schwab quantifies bonds by face value in the exports and in $1,000
    # units over the API. Comparing the two is a unit trap, not drift.
    fixed_income = {
        p.symbol for a in accounts for p in a.positions
        if p.instrument.asset_type == "FIXED_INCOME"
    }

    added = 0
    with Ledger(ledger_path) as ledger:
        for account in accounts:
            last_four = _account_last_four(account)
            account_hash = hashes.get(last_four)
            if account_hash is None:
                continue
            rows = trades_from_transactions(
                client.get_transactions(account_hash), account=last_four
            )
            added += ledger.record_transactions(rows)

        typer.echo(f"Synced trades: {added} new.")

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
            sales = [
                t for t in ledger.transactions(symbol=row.symbol)
                if t.action == "Sell"
            ]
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
            gain = sum((c.gain_loss for c in closed_lots), Decimal("0"))
            typer.echo(
                f"\n  {row.symbol}: realized {gain:,.2f} across "
                f"{len(closed_lots)} lots on {closed}."
            )
            typer.echo(
                "    Computed FIFO. If you specified lots at sale, import "
                "Schwab's realized export -- it supersedes this."
            )
